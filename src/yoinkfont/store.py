from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
from time import time
from uuid import uuid4


SOURCE_TTL = 24 * 60 * 60
PHOTOS = ("upload", "original", "normalized", "mask")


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
                    expires REAL NOT NULL, deleted_source INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects ON DELETE CASCADE,
                    kind TEXT NOT NULL, status TEXT NOT NULL, queued REAL NOT NULL,
                    started REAL, finished REAL, result TEXT, error TEXT
                );
                CREATE INDEX IF NOT EXISTS jobs_queue ON jobs(status, queued);
                CREATE UNIQUE INDEX IF NOT EXISTS jobs_project_kind ON jobs(project, kind);
                CREATE TABLE IF NOT EXISTS assets (
                    project TEXT REFERENCES projects ON DELETE CASCADE, name TEXT, data BLOB,
                    PRIMARY KEY (project, name)
                );
            """)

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

    def create(self, payload: bytes, footers: list[str], sample: bool) -> tuple[str, str]:
        project_id, job_id = uuid4().hex, uuid4().hex
        now = time()
        with self.connect() as db:
            db.execute("INSERT INTO projects VALUES (?, ?, ?, ?, 0)",
                       (project_id, json.dumps(footers), sample, now + SOURCE_TTL))
            db.execute("INSERT INTO assets VALUES (?, 'upload', ?)", (project_id, payload))
            db.execute("INSERT INTO jobs (id, project, kind, status, queued) VALUES "
                       "(?, ?, 'extract', 'queued', ?)", (job_id, project_id, now))
        return project_id, job_id

    def project(self, project_id: str):
        with self.connect() as db:
            row = db.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
            if row is None:
                return None
            jobs = db.execute("SELECT id, kind, status FROM jobs WHERE project=? ORDER BY queued",
                              (project_id,)).fetchall()
        return {**dict(row), "footers": json.loads(row["footers"]), "jobs": [dict(j) for j in jobs]}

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

    def queue_compile(self, project: str) -> str:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT id FROM jobs WHERE project=? AND kind='compile'",
                                  (project,)).fetchone()
            if existing:
                return existing["id"]
            ready = db.execute("SELECT 1 FROM jobs WHERE project=? AND kind='extract' "
                               "AND status='succeeded'", (project,)).fetchone()
            source = db.execute("SELECT 1 FROM projects WHERE id=? AND expires>? "
                                "AND deleted_source=0", (project, time())).fetchone()
            if not ready or not source:
                raise ValueError("A successful extraction and its ink mask are required to compile.")
            job_id = uuid4().hex
            db.execute("INSERT INTO jobs (id, project, kind, status, queued) VALUES "
                       "(?, ?, 'compile', 'queued', ?)", (job_id, project, time()))
            return job_id

    def recover(self):
        with self.connect() as db:
            db.execute("UPDATE jobs SET status='queued', started=NULL WHERE status='running'")

    def claim(self):
        with self.connect() as db:
            row = db.execute("""
                UPDATE jobs SET status='running', started=?
                WHERE id=(SELECT id FROM jobs WHERE status='queued' ORDER BY queued LIMIT 1)
                RETURNING id, project, kind
            """, (time(),)).fetchone()
        return row

    def finish(self, job, assets: dict, result: dict | None = None, error: str | None = None):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            project = db.execute("SELECT expires, deleted_source FROM projects WHERE id=?",
                                 (job["project"],)).fetchone()
            if project is None:
                return
            if project["deleted_source"] or project["expires"] <= time():
                error, result, assets = "The source photo has expired or was removed.", None, {}
            if not error:
                db.executemany("INSERT OR REPLACE INTO assets VALUES (?, ?, ?)",
                               [(job["project"], name, data) for name, data in assets.items()])
            if job["kind"] == "extract":
                db.execute("DELETE FROM assets WHERE project=? AND name='upload'", (job["project"],))
            db.execute("UPDATE jobs SET status=?, finished=?, result=?, error=? WHERE id=?",
                       ("failed" if error else "succeeded", time(), json.dumps(result), error, job["id"]))

    def purge_expired(self):
        with self.connect() as db:
            db.execute("DELETE FROM assets WHERE name IN (?, ?, ?, ?) AND project IN "
                       "(SELECT id FROM projects WHERE expires <= ? OR deleted_source=1)",
                       (*PHOTOS, time()))

    def delete(self, project: str, source_only: bool):
        with self.connect() as db:
            if source_only:
                db.execute("UPDATE projects SET deleted_source=1 WHERE id=?", (project,))
                db.execute("DELETE FROM assets WHERE project=? AND name IN (?, ?, ?, ?)",
                           (project, *PHOTOS))
            else:
                db.execute("DELETE FROM projects WHERE id=?", (project,))
