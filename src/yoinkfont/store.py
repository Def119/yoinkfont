from contextlib import contextmanager
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
from time import time
from typing import Literal
from uuid import uuid4

from PIL import Image, ImageOps

from .extract import rests_on_baseline
from .kerning import DEFAULT_KERNING_BUNDLES, DEFAULT_T_KERNING, inherit_kerning_bundles


SOURCE_TTL = 24 * 60 * 60
PHOTOS = ("upload", "original", "normalized", "mask")


class SourceUnavailable(ValueError):
    pass


class InvalidCrop(ValueError):
    pass


class UploadConflict(ValueError):
    pass


CropBox = tuple[int, int, int, int]


def font_asset_name(name: str, revision: int) -> str:
    return f"{name}:{revision}" if revision else name


def diagnostic_asset_name(run: str, name: str) -> str:
    return f"diagnostic:{run}:{name}"


class Store:
    """The local single-worker project store."""

    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "projects.sqlite3"
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS projects (
                    id TEXT PRIMARY KEY, footers TEXT NOT NULL, sample INTEGER NOT NULL,
                    expires REAL NOT NULL, deleted_source INTEGER NOT NULL DEFAULT 0,
                    revision INTEGER NOT NULL DEFAULT 0, selections TEXT NOT NULL DEFAULT '{}',
                    exclusions TEXT NOT NULL DEFAULT '{}', crop_boxes TEXT NOT NULL DEFAULT '{}',
                    glyph_metrics TEXT NOT NULL DEFAULT '{}', replacements TEXT NOT NULL DEFAULT '{}',
                    font_settings TEXT NOT NULL DEFAULT '{}', sample_fixture TEXT,
                    upload_key TEXT, upload_fingerprint TEXT
                );
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects ON DELETE CASCADE,
                    kind TEXT NOT NULL, status TEXT NOT NULL, queued REAL NOT NULL,
                    started REAL, finished REAL, result TEXT, error TEXT,
                    revision INTEGER NOT NULL DEFAULT 0, min_local_contrast INTEGER
                );
                CREATE INDEX IF NOT EXISTS jobs_queue ON jobs(status, queued);
                CREATE TABLE IF NOT EXISTS assets (
                    project TEXT REFERENCES projects ON DELETE CASCADE, name TEXT, data BLOB,
                    PRIMARY KEY (project, name)
                );
            """)
            db.execute("BEGIN IMMEDIATE")
            for table, column, definition in (
                ("projects", "revision", "INTEGER NOT NULL DEFAULT 0"),
                ("projects", "selections", "TEXT NOT NULL DEFAULT '{}'"),
                ("projects", "exclusions", "TEXT NOT NULL DEFAULT '{}'"),
                ("projects", "crop_boxes", "TEXT NOT NULL DEFAULT '{}'"),
                ("projects", "glyph_metrics", "TEXT NOT NULL DEFAULT '{}'"),
                ("projects", "replacements", "TEXT NOT NULL DEFAULT '{}'"),
                ("projects", "font_settings", "TEXT NOT NULL DEFAULT '{}'"),
                ("projects", "sample_fixture", "TEXT"),
                ("projects", "upload_key", "TEXT"),
                ("projects", "upload_fingerprint", "TEXT"),
                ("jobs", "revision", "INTEGER NOT NULL DEFAULT 0"),
                ("jobs", "min_local_contrast", "INTEGER"),
            ):
                columns = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
                if column not in columns:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS jobs_project_main_revision "
                       "ON jobs(project, kind, revision) WHERE kind IN ('extract','compile')")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS jobs_project_diagnostic_setting "
                       "ON jobs(project, revision, min_local_contrast) WHERE kind='diagnostic'")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS projects_upload_key ON projects(upload_key) "
                       "WHERE upload_key IS NOT NULL")
            db.execute("DROP INDEX IF EXISTS jobs_project_kind_revision")
            db.execute("DROP INDEX IF EXISTS jobs_project_kind")

    @classmethod
    def local(cls):
        return cls(Path(os.environ.get("YOINKFONT_DATA", ".yoinkfont")))

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def create(self, payload: bytes, footers: list[str], sample: bool, *,
               sample_fixture: str | None = None,
               upload_retry: tuple[str, str] | None = None) -> tuple[str, str]:
        project_id, job_id = uuid4().hex, uuid4().hex
        now = time()
        with self.connect() as db:
            upload_key, fingerprint = upload_retry or (None, None)
            if upload_key is not None:
                db.execute("BEGIN IMMEDIATE")
                existing = db.execute("SELECT projects.id AS project, projects.upload_fingerprint, jobs.id AS job "
                                      "FROM projects JOIN jobs ON jobs.project=projects.id AND jobs.kind='extract' "
                                      "WHERE projects.upload_key=?", (upload_key,)).fetchone()
                if existing:
                    if existing["upload_fingerprint"] != fingerprint:
                        raise UploadConflict("This upload key was already used for a different photo or prompt.")
                    return existing["project"], existing["job"]
            db.execute("INSERT INTO projects (id, footers, sample, expires, font_settings, sample_fixture, "
                       "upload_key, upload_fingerprint) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       (project_id, json.dumps(footers), sample, now + SOURCE_TTL,
                        json.dumps({"t_kerning": DEFAULT_T_KERNING, "kerning_bundles": DEFAULT_KERNING_BUNDLES}),
                        sample_fixture, upload_key, fingerprint))
            db.execute("INSERT INTO assets VALUES (?, 'upload', ?)", (project_id, payload))
            db.execute("INSERT INTO jobs (id, project, kind, status, queued) VALUES "
                       "(?, ?, 'extract', 'queued', ?)", (job_id, project_id, now))
        return project_id, job_id

    def project(self, project_id: str):
        with self.connect() as db:
            db.execute("BEGIN")
            row = db.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
            if row is None:
                return None
            jobs = db.execute("SELECT id, kind, status, revision FROM jobs WHERE project=? "
                              "AND (kind='extract' OR (kind='compile' AND revision=?)) ORDER BY queued",
                              (project_id, row["revision"])).fetchall()
            published = db.execute("SELECT id, revision FROM jobs WHERE project=? AND kind='compile' "
                                   "AND status='succeeded' ORDER BY revision DESC LIMIT 1", (project_id,)).fetchone()
        state = dict(row)
        del state["selections"]
        del state["exclusions"]
        del state["crop_boxes"]
        del state["glyph_metrics"]
        del state["replacements"]
        del state["upload_key"]
        del state["upload_fingerprint"]
        state["font_settings"] = json.loads(state["font_settings"])
        return {**state, "footers": json.loads(row["footers"]), "jobs": [dict(j) for j in jobs],
                "last_compiled": dict(published) if published else None}

    def job(self, job_id: str):
        with self.connect() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            return None
        return {**dict(row), "result": json.loads(row["result"]) if row["result"] else None}

    def asset(self, project: str, name: str):
        with self.connect() as db:
            row = db.execute("SELECT data FROM assets WHERE project=? AND name=?", (project, name)).fetchone()
        return row["data"] if row else None

    def automatic_woff2(self, project: str):
        return self.asset(project, "woff2") or self.asset(project, "automatic")

    def automatic_extraction(self, project: str) -> dict | None:
        result = self.extraction_result(project)
        return result["extraction"] if result else None

    def extraction_result(self, project: str) -> dict | None:
        with self.connect() as db:
            row = db.execute("SELECT result FROM jobs WHERE project=? AND kind='extract' AND status='succeeded'",
                             (project,)).fetchone()
        return json.loads(row["result"]) if row else None

    def glyphs(self, project: str) -> dict | None:
        with self.connect() as db:
            row = db.execute("""
                SELECT projects.revision, projects.selections, projects.exclusions, projects.crop_boxes,
                       projects.glyph_metrics, projects.replacements, jobs.result
                FROM projects JOIN jobs ON jobs.project = projects.id
                WHERE projects.id=? AND jobs.kind='extract' AND jobs.status='succeeded'
            """, (project,)).fetchone()
        if row is None:
            return None
        return apply_review(json.loads(row["result"])["extraction"],
                            json.loads(row["selections"]), json.loads(row["exclusions"]),
                            json.loads(row["crop_boxes"]), json.loads(row["glyph_metrics"]),
                            json.loads(row["replacements"]), row["revision"])

    def edit_candidate(self, project: str, character: str, candidate: str, revision: int,
                       operation: Literal["select", "exclude", "restore", "recrop", "metrics", "replace"],
                       box: CropBox | None = None, metrics: dict[str, int] | None = None,
                       replacement: dict | None = None) -> dict:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            state = db.execute("SELECT * FROM projects WHERE id=?", (project,)).fetchone()
            if state is None:
                raise LookupError("Project not found.")
            if state["deleted_source"] or state["expires"] <= time():
                raise SourceUnavailable("The source photo has expired or was removed.")
            if revision != state["revision"]:
                raise ValueError("This project has a newer edit. Reload before saving.")
            row = db.execute("SELECT result FROM jobs WHERE project=? AND kind='extract' "
                             "AND status='succeeded'", (project,)).fetchone()
            if row is None:
                raise ValueError("The extraction is not ready.")
            extraction = json.loads(row["result"])["extraction"]
            slot = next((item for item in extraction["glyphs"] if item["character"] == character), None)
            if slot is None:
                raise KeyError("Choose a letter slot from this project.")
            replacements = json.loads(state["replacements"])
            previous = replacements.get(character)
            if previous:
                slot["candidates"].append(previous)
            original = next((item for item in slot["candidates"] if item["id"] == candidate), None)
            if original is None and operation != "replace":
                raise KeyError("Choose a candidate from this letter slot.")
            selections = json.loads(state["selections"])
            exclusions = json.loads(state["exclusions"])
            crop_boxes = json.loads(state["crop_boxes"])
            glyph_metrics = json.loads(state["glyph_metrics"])
            excluded = set(exclusions.get(character, []))
            selected = selections.get(character, slot["selected"])
            if operation == "replace":
                scale_candidate = previous.get("scale_candidate") if selected == candidate and previous else selected
                new_candidate = {**replacement, "id": candidate, "scale_candidate": scale_candidate}
                changed = selected != candidate or previous != new_candidate
                if changed:
                    replacements[character] = new_candidate
                    selections[character] = candidate
                    glyph_metrics.pop(candidate, None)
                    if candidate in excluded:
                        exclusions[character] = sorted(excluded - {candidate})
            elif operation == "select":
                if candidate in excluded:
                    raise ValueError("Restore this crop before selecting it.")
                changed = candidate != selected
                if changed:
                    if candidate == slot["selected"]:
                        selections.pop(character, None)
                    else:
                        selections[character] = candidate
            elif operation == "recrop":
                if candidate in excluded:
                    raise ValueError("Restore this crop before adjusting it.")
                if "replacement" in original:
                    raise InvalidCrop("Use Adjust metrics or replace this outline again.")
                adjusted = list(box) if box is not None else original["box"]
                saved = crop_boxes.get(candidate)
                if box is None or adjusted == original["box"]:
                    changed = crop_boxes.pop(candidate, None) is not None
                elif isinstance(saved, dict) and adjusted == saved["box"]:
                    changed = False
                elif adjusted == saved and not rests_on_baseline(character):
                    changed = False
                else:
                    mask = db.execute("SELECT data FROM assets WHERE project=? AND name='mask'",
                                      (project,)).fetchone()
                    if mask is None:
                        raise SourceUnavailable("The ink mask is no longer available.")
                    ink_bottom = crop_ink_bottom(mask["data"], box)
                    baseline = ink_bottom if rests_on_baseline(character) else original["baseline"]
                    crop_boxes[candidate] = {"box": adjusted, "baseline": baseline}
                    changed = True
            elif operation == "metrics":
                if candidate in excluded:
                    raise ValueError("Restore this crop before adjusting its metrics.")
                adjustment = metrics or {}
                changed = adjustment != glyph_metrics.get(candidate, {})
                if adjustment:
                    glyph_metrics[candidate] = adjustment
                else:
                    glyph_metrics.pop(candidate, None)
            else:
                if operation == "exclude":
                    if candidate == selected:
                        raise ValueError("Select another crop before excluding this one.")
                    changed = candidate not in excluded
                    excluded.add(candidate)
                else:
                    changed = candidate in excluded
                    excluded.discard(candidate)
                if excluded:
                    exclusions[character] = sorted(excluded)
                else:
                    exclusions.pop(character, None)
            if changed:
                revision += 1
                db.execute("UPDATE projects SET revision=?, selections=?, exclusions=?, crop_boxes=?, "
                           "glyph_metrics=?, replacements=? WHERE id=?",
                           (revision, json.dumps(selections), json.dumps(exclusions), json.dumps(crop_boxes),
                            json.dumps(glyph_metrics), json.dumps(replacements), project))
                supersede_compiles(db, project, revision)
            if previous:
                slot["candidates"].pop()
            return apply_review(extraction, selections, exclusions, crop_boxes, glyph_metrics, replacements, revision)

    def set_font_settings(self, project: str, revision: int, settings: dict) -> dict:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            state = db.execute("SELECT revision, expires, deleted_source, font_settings FROM projects WHERE id=?",
                               (project,)).fetchone()
            if state is None:
                raise LookupError("Project not found.")
            if state["deleted_source"] or state["expires"] <= time():
                raise SourceUnavailable("The source photo has expired or was removed.")
            if revision != state["revision"]:
                raise ValueError("This project has a newer edit. Reload before saving.")
            ready = db.execute("SELECT 1 FROM jobs WHERE project=? AND kind='extract' AND status='succeeded'",
                               (project,)).fetchone()
            if not ready:
                raise ValueError("The extraction is not ready.")
            saved = json.loads(state["font_settings"])
            settings = inherit_kerning_bundles(settings, saved)
            if settings != saved:
                revision += 1
                db.execute("UPDATE projects SET revision=?, font_settings=? WHERE id=?",
                           (revision, json.dumps(settings), project))
                supersede_compiles(db, project, revision)
        return {"revision": revision, "font_settings": settings}

    def queue_compile(self, project: str, revision: int | None = None) -> str:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            state = db.execute("SELECT revision, expires, deleted_source FROM projects WHERE id=?",
                               (project,)).fetchone()
            if state is None:
                raise ValueError("Project not found.")
            current = state["revision"]
            if revision is not None and revision != current:
                raise ValueError("This project has a newer edit. Reload before compiling.")
            existing = db.execute("SELECT id FROM jobs WHERE project=? AND kind='compile' AND revision=?",
                                  (project, current)).fetchone()
            if existing:
                return existing["id"]
            ready = db.execute("SELECT 1 FROM jobs WHERE project=? AND kind='extract' "
                               "AND status='succeeded'", (project,)).fetchone()
            if not ready or state["deleted_source"] or state["expires"] <= time():
                raise ValueError("A successful extraction and its ink mask are required to compile.")
            job_id = uuid4().hex
            db.execute("INSERT INTO jobs (id, project, kind, status, queued, revision) VALUES "
                       "(?, ?, 'compile', 'queued', ?, ?)", (job_id, project, time(), current))
            return job_id

    def recover(self):
        with self.connect() as db:
            db.execute("UPDATE jobs SET status='queued', started=NULL WHERE status='running'")

    def diagnostic_runs(self, project: str) -> list[dict]:
        with self.connect() as db:
            rows = db.execute("SELECT id, status, revision, min_local_contrast FROM jobs "
                              "WHERE project=? AND kind='diagnostic' ORDER BY queued DESC", (project,)).fetchall()
        return [dict(row) for row in rows]

    def queue_diagnostic(self, project: str, revision: int, min_local_contrast: int) -> str:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            state = db.execute("SELECT revision, expires, deleted_source FROM projects WHERE id=?", (project,)).fetchone()
            if not state or state["deleted_source"] or state["expires"] <= time():
                raise SourceUnavailable("The source photo has expired or was removed.")
            if revision != state["revision"]:
                raise ValueError("This project has a newer edit. Reload before starting a rerun.")
            ready = db.execute("SELECT 1 FROM assets WHERE project=? AND name='normalized'", (project,)).fetchone()
            if not ready:
                raise ValueError("A normalized page is required for a rerun.")
            existing = db.execute("SELECT id, status FROM jobs WHERE project=? AND kind='diagnostic' "
                                  "AND revision=? AND min_local_contrast=?",
                                  (project, revision, min_local_contrast)).fetchone()
            if existing:
                if existing["status"] == "failed":
                    db.execute("UPDATE jobs SET status='queued', queued=?, started=NULL, finished=NULL, "
                               "result=NULL, error=NULL WHERE id=?", (time(), existing["id"]))
                return existing["id"]
            job_id = uuid4().hex
            db.execute("INSERT INTO jobs (id, project, kind, status, queued, revision, min_local_contrast) "
                       "VALUES (?, ?, 'diagnostic', 'queued', ?, ?, ?)",
                       (job_id, project, time(), revision, min_local_contrast))
            return job_id

    def claim(self):
        with self.connect() as db:
            row = db.execute("""
                UPDATE jobs SET status='running', started=?
                WHERE id=(SELECT id FROM jobs WHERE status='queued' ORDER BY queued LIMIT 1)
                RETURNING id, project, kind, revision, min_local_contrast, queued, started
            """, (time(),)).fetchone()
        return row

    def finish(self, job, assets: dict, result: dict | None = None, error: str | None = None):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            project = db.execute("SELECT expires, deleted_source, revision FROM projects WHERE id=?",
                                 (job["project"],)).fetchone()
            if project is None:
                return
            if job["kind"] == "compile" and job["revision"] != project["revision"]:
                return
            if project["deleted_source"] or project["expires"] <= time():
                error, result, assets = "The source photo has expired or was removed.", None, {}
            if not error:
                if job["kind"] == "compile":
                    assets = {name if name == "automatic" else font_asset_name(name, job["revision"]): data
                              for name, data in assets.items()}
                elif job["kind"] == "diagnostic":
                    assets = {diagnostic_asset_name(job["id"], name): data for name, data in assets.items()}
                db.executemany("INSERT OR REPLACE INTO assets VALUES (?, ?, ?)",
                               [(job["project"], name, data) for name, data in assets.items()])
            if job["kind"] == "extract":
                db.execute("DELETE FROM assets WHERE project=? AND name='upload'", (job["project"],))
            db.execute("UPDATE jobs SET status=?, finished=?, result=?, error=? WHERE id=?",
                       ("failed" if error else "succeeded", time(), json.dumps(result), error, job["id"]))

    def purge_expired(self):
        with self.connect() as db:
            db.execute("DELETE FROM assets WHERE (name IN (?, ?, ?, ?) OR name LIKE 'diagnostic:%') AND project IN "
                       "(SELECT id FROM projects WHERE expires <= ? OR deleted_source=1)",
                       (*PHOTOS, time()))

    def delete(self, project: str, source_only: bool):
        with self.connect() as db:
            if source_only:
                db.execute("UPDATE projects SET deleted_source=1 WHERE id=?", (project,))
                db.execute("DELETE FROM assets WHERE project=? AND (name IN (?, ?, ?, ?) OR name LIKE 'diagnostic:%')",
                           (project, *PHOTOS))
            else:
                db.execute("DELETE FROM projects WHERE id=?", (project,))


def supersede_compiles(db, project, revision):
    db.execute("UPDATE jobs SET status='failed', finished=?, error=? WHERE project=? "
               "AND kind='compile' AND revision<? AND status IN ('queued','running')",
               (time(), "Compilation was superseded by a newer edit.", project, revision))


def crop_ink_bottom(mask: bytes, box: CropBox) -> int:
    left, top, right, bottom = box
    with Image.open(BytesIO(mask)) as image:
        if not (0 <= left < right <= image.width and 0 <= top < bottom <= image.height):
            raise InvalidCrop("Place all four crop edges inside the page.")
        ink = ImageOps.invert(image.crop(box).convert("L")).getbbox()
        if ink is None:
            raise InvalidCrop("Include some ink in the crop.")
        return top + ink[3]


def apply_review(extraction: dict, selections: dict, exclusions: dict, crop_boxes: dict,
                 glyph_metrics: dict, replacements: dict, revision: int) -> dict:
    for slot in extraction["glyphs"]:
        slot["automatic_selected"] = slot["selected"]
        character = slot["character"]
        slot["selected"] = selections.get(character, slot["selected"])
        excluded = set(exclusions.get(character, []))
        replacement = replacements.get(character)
        if replacement:
            slot["candidates"].append(replacement)
        for candidate in slot["candidates"]:
            if candidate["id"] in glyph_metrics:
                candidate["metrics"] = glyph_metrics[candidate["id"]]
            crop = crop_boxes.get(candidate["id"])
            if crop is not None:
                candidate["automatic_box"] = candidate["box"]
                if isinstance(crop, dict):
                    candidate["box"] = crop["box"]
                    if crop["baseline"] != candidate["baseline"]:
                        candidate["automatic_baseline"] = candidate["baseline"]
                        candidate["baseline"] = crop["baseline"]
                else:
                    candidate["box"] = crop
                    if rests_on_baseline(character):
                        candidate["crop_baseline_pending"] = True
        if replacement:
            for candidate in slot["candidates"]:
                if candidate["id"] == replacement["scale_candidate"]:
                    slot["scale_crop"] = {"box": candidate["box"], "baseline": candidate["baseline"]}
                    break
        if excluded:
            slot["excluded_candidates"] = [item for item in slot["candidates"] if item["id"] in excluded]
            slot["candidates"] = [item for item in slot["candidates"] if item["id"] not in excluded]
        if character in selections or excluded:
            slot["alternates"] = [item for item in slot.get("alternates", [])
                                  if item != slot["selected"] and item not in excluded]
    extraction["revision"] = revision
    return extraction
