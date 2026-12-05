from hashlib import sha256
import json
from pathlib import Path
from time import time
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, File, Form, Header, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__
from .alternates import contextual_crops
from .compiler import compile_automatic_woff2, compile_font, font_line_height, preview_glyph_metrics
from .diagnostics import baseline_contrast
from .fixture import SAMPLE_UPLOAD_NAMES, SampleFixture, sample_page
from .font_style import MAX_CAP_HEIGHT, MIN_CAP_HEIGHT
from .kerning import DEFAULT_KERNING_BUNDLES, bundle_pair, inherit_kerning_bundles
from .ligatures import joined_crops
from .preprocess import MAX_BYTES
from .prompts import PROMPT_ID, expected_text, manifest
from .replacement import DRAWING_BYTES, IMAGE_BYTES, drawing_ink, image_ink, replacement_vector
from .store import (PHOTOS, CropBox, InvalidCrop, SourceUnavailable, Store, UploadConflict,
                    diagnostic_asset_name, font_asset_name)


class CandidateSelection(BaseModel):
    candidate_id: Annotated[str, Field(min_length=1)]
    revision: Annotated[int, Field(ge=0, strict=True)]


class CandidateCrop(CandidateSelection):
    box: tuple[StrictInt, StrictInt, StrictInt, StrictInt] | None


class GlyphMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid")

    baseline_shift: Annotated[StrictInt, Field(ge=-2000, le=2000)] = 0
    scale_percent: Annotated[StrictInt, Field(ge=25, le=300)] = 100
    clockwise_degrees: Annotated[StrictInt, Field(ge=-180, le=180)] = 0
    left_spacing: Annotated[StrictInt, Field(ge=-1000, le=1000)] = 0
    right_spacing: Annotated[StrictInt, Field(ge=-1000, le=1000)] = 0


class CandidateMetrics(CandidateSelection):
    metrics: GlyphMetrics | None


KerningPair = Annotated[str, Field(min_length=2, max_length=2, pattern=r"^[!-~]{2}$")]
KerningAmount = Annotated[StrictInt, Field(ge=-200, le=200)]
ContextPair = Annotated[str, Field(min_length=2, max_length=2, pattern=r"^[A-Za-z]{2}$")]
ContextCrop = Annotated[str, Field(min_length=1, max_length=64)]


class FontSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    weight: Annotated[StrictInt, Field(ge=-24, le=32)] = 0
    letter_spacing: Annotated[StrictInt, Field(ge=-60, le=150)] = 0
    line_height_percent: Annotated[StrictInt, Field(ge=80, le=180)] = 100
    slant_degrees: Annotated[StrictInt, Field(ge=-20, le=20)] = 0
    align_capitals: StrictBool = False
    cap_height_units: Annotated[StrictInt, Field(ge=MIN_CAP_HEIGHT, le=MAX_CAP_HEIGHT)] | None = None
    t_kerning: KerningAmount | None = None
    kerning_bundles: dict[str, KerningAmount] | None = None
    kerning: dict[KerningPair, KerningAmount] = Field(default_factory=dict, max_length=128)
    contextual_alternates: dict[ContextPair, ContextCrop] = Field(default_factory=dict, max_length=64)
    ligatures: dict[ContextPair, Annotated[StrictInt, Field(ge=0)]] = Field(default_factory=dict, max_length=64)

    @field_validator("kerning")
    @classmethod
    def omit_neutral_pairs(cls, pairs):
        return {pair: amount for pair, amount in pairs.items() if amount or bundle_pair(pair)}

    @field_validator("kerning_bundles")
    @classmethod
    def known_bundles(cls, bundles):
        if bundles is not None and bundles.keys() - DEFAULT_KERNING_BUNDLES.keys():
            raise ValueError("Choose a supported kerning bundle.")
        return bundles


class FontSettingsEdit(BaseModel):
    revision: Annotated[int, Field(ge=0, strict=True)]
    settings: FontSettings


class FontSettingsPreview(FontSettingsEdit):
    suggest_for: ContextPair | None = None


class DiagnosticRerun(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: Annotated[int, Field(ge=0, strict=True)]
    min_local_contrast: Annotated[int, Field(ge=1, le=64, strict=True)]


def create_app(store: Store | None = None) -> FastAPI:
    app = FastAPI(title="Yoinkfont", version=__version__)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"])
    database = store if store is not None else Store.local()
    web = Path(__file__).with_name("web")
    app.mount("/static", StaticFiles(directory=web), name="static")

    @app.middleware("http")
    async def check_local_origin(request: Request, call_next):
        origin = request.headers.get("origin")
        if (request.method in {"POST", "DELETE", "PATCH", "PUT"} and origin
                and urlsplit(origin).netloc != request.headers.get("host")):
            return Response("Use the local Yoinkfont origin.", status_code=403)
        response = await call_next(request)
        if request.url.path.startswith("/v1/projects") or request.url.path.startswith("/v1/jobs"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/", include_in_schema=False)
    def home():
        return FileResponse(web / "index.html")

    @app.get("/v1/prompts")
    def prompts():
        return [manifest()]

    @app.get("/v1/sample")
    def sample(footers: str = "", fixture: SampleFixture = "print"):
        selected = parse_footers(footers)
        image, _ = sample_page(selected, fixture=fixture)
        return Response(image, media_type="image/png")

    @app.post("/v1/projects", status_code=202)
    def upload(
        image: Annotated[UploadFile, File()],
        prompt_id: Annotated[str, Form()] = PROMPT_ID,
        footers: Annotated[str, Form()] = "",
        idempotency_key: Annotated[str | None, Header(min_length=1, max_length=128)] = None,
    ):
        if prompt_id != PROMPT_ID:
            raise HTTPException(422, "Unknown prompt. Choose a prompt listed by this service.")
        selected = parse_footers(footers)
        payload = image.file.read(MAX_BYTES + 1)
        if len(payload) > MAX_BYTES:
            raise HTTPException(413, "Use a JPEG, PNG, or WebP image under 12 MiB.")
        fixture = SAMPLE_UPLOAD_NAMES.get(image.filename)
        is_sample = fixture is not None and payload == sample_page(selected, fixture=fixture)[0]
        sample_fixture = fixture if is_sample else None
        retry = None
        if idempotency_key is not None:
            fingerprint = sha256(json.dumps([prompt_id, selected, sample_fixture]).encode("utf-8"))
            fingerprint.update(payload)
            retry = idempotency_key, fingerprint.hexdigest()
        try:
            project_id, job_id = database.create(payload, selected, is_sample,
                                                 sample_fixture=sample_fixture, upload_retry=retry)
        except UploadConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"project_id": project_id, "job_id": job_id, "status_url": f"/v1/jobs/{job_id}",
                "source_expires_at": database.project(project_id)["expires"]}

    @app.get("/v1/projects/{project_id}")
    def project(project_id: str):
        row = lookup_project(database, project_id)
        return {**row, "source_available": bool(row["expires"] > time() and not row["deleted_source"])}

    @app.get("/v1/jobs/{job_id}")
    def job(job_id: str):
        row = database.job(job_id)
        if row is None:
            raise HTTPException(404, "Job not found.")
        return row

    @app.get("/v1/projects/{project_id}/glyphs")
    def glyphs(project_id: str):
        lookup_project(database, project_id)
        result = database.glyphs(project_id)
        if result is None:
            raise HTTPException(409, "The extraction is not ready.")
        if any(word.get("proposed_cut") for word in result["words"]):
            mask = database.asset(project_id, "mask")
            if mask is not None:
                result["joined_crops"] = joined_crops(mask, result)
        return public_review(result)

    @app.patch("/v1/projects/{project_id}/settings")
    def save_font_settings(project_id: str, edit: FontSettingsEdit):
        if edit.settings.contextual_alternates or edit.settings.ligatures:
            project, reviewed, mask = preview_source(project_id, edit.revision)
            check_contextual_choices(project, reviewed, edit.settings.contextual_alternates)
            check_ligature_choices(project, reviewed, mask, edit.settings.ligatures)
        try:
            return database.set_font_settings(project_id, edit.revision, edit.settings.model_dump(exclude_defaults=True))
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except SourceUnavailable as exc:
            raise HTTPException(410, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    def preview_source(project_id: str, revision: int):
        project = lookup_project(database, project_id)
        if project["deleted_source"] or project["expires"] <= time():
            raise HTTPException(410, "The source photo has expired or was removed.")
        reviewed = database.glyphs(project_id)
        if reviewed is None:
            raise HTTPException(409, "The extraction is not ready.")
        if revision != project["revision"] or revision != reviewed["revision"]:
            raise HTTPException(409, "This project has a newer edit. Reload to preview it.")
        mask = database.asset(project_id, "mask")
        if mask is None:
            raise HTTPException(410, "The ink mask is no longer available.")
        return project, reviewed, mask

    def check_contextual_choices(project, reviewed, rules):
        saved = project["font_settings"].get("contextual_alternates", {})
        changed = {pair: crop for pair, crop in rules.items() if saved.get(pair) != crop}
        unavailable = changed.keys() - contextual_crops(reviewed, changed).keys()
        if unavailable:
            pair = min(unavailable)
            raise HTTPException(422, f"Choose an available alternate crop for “{pair}”.")

    def check_ligature_choices(project, reviewed, mask, rules):
        saved = project["font_settings"].get("ligatures", {})
        changed = {pair: word for pair, word in rules.items() if saved.get(pair) != word}
        crops = joined_crops(mask, reviewed, changed)
        available = {slot["character"] for slot in reviewed["glyphs"] if slot["selected"]}
        for pair, word in changed.items():
            if crops.get(word, {}).get("pair") != pair or not available.issuperset(pair):
                raise HTTPException(422, f"Choose a detected join for “{pair}” with both letters available separately.")

    @app.post("/v1/projects/{project_id}/settings/preview")
    def preview_font_settings(project_id: str, edit: FontSettingsPreview):
        project, reviewed, mask = preview_source(project_id, edit.revision)
        check_contextual_choices(project, reviewed, edit.settings.contextual_alternates)
        check_ligature_choices(project, reviewed, mask, edit.settings.ligatures)
        settings = inherit_kerning_bundles(edit.settings.model_dump(exclude_defaults=True), project["font_settings"])
        try:
            assets, report = compile_font(
                mask, reviewed, settings=settings, formats=("woff2",), suggest_for=edit.suggest_for,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return Response(assets["woff2"], media_type="font/woff2", headers={
            "X-Yoinkfont-Line-Height": str(report["line_height_units"]),
            "X-Yoinkfont-Weight-Limited": str(len(report["weight_limited"])),
            "X-Yoinkfont-Kerning": json.dumps(report["kerning"], separators=(",", ":")),
            "X-Yoinkfont-Kerning-Bundle": json.dumps(report["kerning_bundle"], separators=(",", ":")),
            "X-Yoinkfont-Kerning-Bundles": json.dumps(report["kerning_bundles"], separators=(",", ":")),
            "X-Yoinkfont-Cap-Alignment": json.dumps(report["cap_alignment"], separators=(",", ":")),
            "X-Yoinkfont-Contextual-Alternates": json.dumps(report["contextual_alternates"], separators=(",", ":")),
            "X-Yoinkfont-Contextual-Suggestion": json.dumps(report["contextual_suggestion"], separators=(",", ":")),
            "X-Content-Type-Options": "nosniff",
        })

    def edit_glyph(project_id: str, codepoint: int, candidate_id: str, revision: int,
                   operation: Literal["select", "exclude", "restore", "recrop", "metrics"],
                   box: CropBox | None = None, metrics: dict[str, int] | None = None):
        if not 0 <= codepoint <= 0x10FFFF:
            raise HTTPException(422, "Use the letter's Unicode code point.")
        try:
            return public_review(
                database.edit_candidate(project_id, chr(codepoint), candidate_id, revision, operation, box, metrics)
            )
        except KeyError as exc:
            raise HTTPException(422, exc.args[0]) from exc
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except SourceUnavailable as exc:
            raise HTTPException(410, str(exc)) from exc
        except InvalidCrop as exc:
            raise HTTPException(422, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.patch("/v1/projects/{project_id}/glyphs/{codepoint}")
    def select_glyph(project_id: str, codepoint: int, selection: CandidateSelection):
        return edit_glyph(project_id, codepoint, selection.candidate_id, selection.revision, "select")

    @app.patch("/v1/projects/{project_id}/glyphs/{codepoint}/crop")
    def recrop_glyph(project_id: str, codepoint: int, crop: CandidateCrop):
        return edit_glyph(project_id, codepoint, crop.candidate_id, crop.revision, "recrop", crop.box)

    @app.patch("/v1/projects/{project_id}/glyphs/{codepoint}/metrics")
    def adjust_glyph(project_id: str, codepoint: int, adjustment: CandidateMetrics):
        metrics = adjustment.metrics.model_dump(exclude_defaults=True) if adjustment.metrics is not None else None
        return edit_glyph(project_id, codepoint, adjustment.candidate_id, adjustment.revision,
                          "metrics", metrics=metrics)

    @app.put("/v1/projects/{project_id}/glyphs/{codepoint}/replace")
    def replace_glyph(project_id: str, codepoint: int, revision: Annotated[int, Form(ge=0)],
                      image: Annotated[UploadFile | None, File()] = None,
                      strokes: Annotated[str | None, Form(max_length=DRAWING_BYTES)] = None):
        project = lookup_project(database, project_id)
        if project["deleted_source"] or project["expires"] <= time():
            raise HTTPException(410, "The source photo has expired or was removed.")
        reviewed = database.glyphs(project_id)
        if reviewed is None:
            raise HTTPException(409, "The extraction is not ready.")
        if revision != reviewed["revision"]:
            raise HTTPException(409, "This project has a newer edit. Reload before saving.")
        slot = next((item for item in reviewed["glyphs"] if ord(item["character"]) == codepoint), None)
        if slot is None:
            raise HTTPException(422, "Choose a letter slot from this project.")
        if (image is None) == (strokes is None):
            raise HTTPException(422, "Send one cropped letter image or one drawing.")
        mask = database.asset(project_id, "mask")
        if mask is None:
            raise HTTPException(410, "The ink mask is no longer available.")
        try:
            if image is not None:
                payload = image.file.read(IMAGE_BYTES + 1)
                if len(payload) > IMAGE_BYTES:
                    raise HTTPException(413, "Use a cropped JPEG, PNG, or WebP image under 4 MiB.")
                source, ink = "image", image_ink(payload)
            else:
                source, ink = "drawing", drawing_ink(strokes)
            vector = replacement_vector(ink, source, mask, reviewed, slot["character"])
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        try:
            return public_review(database.edit_candidate(
                project_id, slot["character"], f"manual-{codepoint}", revision, "replace",
                replacement={"replacement": source, "outline": vector},
            ))
        except SourceUnavailable as exc:
            raise HTTPException(410, str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/v1/projects/{project_id}/glyphs/{codepoint}/metrics/preview")
    def preview_metrics(project_id: str, codepoint: int, adjustment: CandidateMetrics):
        project, reviewed, mask = preview_source(project_id, adjustment.revision)
        slot = next((item for item in reviewed["glyphs"] if ord(item["character"]) == codepoint), None)
        candidate = next((item for item in slot["candidates"] if item["id"] == adjustment.candidate_id),
                         None) if slot else None
        if candidate is None:
            raise HTTPException(422, "Choose an available crop from this letter slot.")
        metrics = adjustment.metrics.model_dump(exclude_defaults=True) if adjustment.metrics is not None else {}
        try:
            return preview_glyph_metrics(mask, reviewed, slot["character"], candidate, metrics, project["font_settings"])
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/v1/projects/{project_id}/glyphs/{codepoint}/outline")
    def inspect_outline(project_id: str, codepoint: int, candidate_id: Annotated[str, Query(min_length=1)],
                        revision: Annotated[int, Query(ge=0)], automatic: bool = False):
        project, reviewed, mask = preview_source(project_id, revision)
        extraction = database.automatic_extraction(project_id) if automatic else reviewed
        if extraction is None:
            raise HTTPException(409, "The automatic extraction is unavailable.")
        slot = next((item for item in extraction["glyphs"] if ord(item["character"]) == codepoint), None)
        candidate = None
        if slot:
            candidates = (*slot["candidates"], *slot.get("excluded_candidates", ()))
            candidate = next((item for item in candidates if item["id"] == candidate_id), None)
        if candidate is None:
            raise HTTPException(404, "This crop is unavailable in the selected inspection view.")
        settings = {} if automatic else project["font_settings"]
        try:
            return preview_glyph_metrics(mask, extraction, slot["character"], candidate,
                                         candidate.get("metrics", {}), settings)["draft"]
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.delete("/v1/projects/{project_id}/glyphs/{codepoint}/alternates/{candidate_id}")
    def exclude_glyph_candidate(project_id: str, codepoint: int, candidate_id: str,
                                revision: Annotated[int, Query(ge=0)]):
        return edit_glyph(project_id, codepoint, candidate_id, revision, "exclude")

    @app.put("/v1/projects/{project_id}/glyphs/{codepoint}/alternates/{candidate_id}")
    def restore_glyph_candidate(project_id: str, codepoint: int, candidate_id: str,
                                revision: Annotated[int, Query(ge=0)]):
        return edit_glyph(project_id, codepoint, candidate_id, revision, "restore")

    @app.post("/v1/projects/{project_id}/compile", status_code=202)
    def compile_project(project_id: str, revision: Annotated[int | None, Query(ge=0)] = None):
        lookup_project(database, project_id)
        try:
            job_id = database.queue_compile(project_id, revision)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"project_id": project_id, "job_id": job_id, "status_url": f"/v1/jobs/{job_id}"}

    @app.get("/v1/projects/{project_id}/diagnostic-runs")
    def diagnostic_runs(project_id: str):
        lookup_project(database, project_id)
        baseline = database.extraction_result(project_id)
        return {"original_contrast": baseline_contrast(baseline) if baseline else None,
                "runs": database.diagnostic_runs(project_id)}

    @app.post("/v1/projects/{project_id}/diagnostic-runs", status_code=202)
    def create_diagnostic(project_id: str, options: DiagnosticRerun):
        project = lookup_project(database, project_id)
        if project["deleted_source"] or project["expires"] <= time():
            raise HTTPException(410, "The source photo has expired or was removed.")
        baseline = database.extraction_result(project_id)
        if baseline is None:
            raise HTTPException(409, "Finish the original extraction before starting a rerun.")
        if options.min_local_contrast == baseline_contrast(baseline):
            raise HTTPException(422, "Choose a contrast different from the original run.")
        try:
            run_id = database.queue_diagnostic(project_id, options.revision, options.min_local_contrast)
        except SourceUnavailable as exc:
            raise HTTPException(410, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"run_id": run_id, "status_url": f"/v1/jobs/{run_id}"}

    def completed_diagnostic(project_id: str, run_id: str):
        run = database.job(run_id)
        if not run or run["project"] != project_id or run["kind"] != "diagnostic":
            raise HTTPException(404, "Diagnostic rerun not found.")
        if run["status"] != "succeeded":
            raise HTTPException(409, "This rerun has no completed comparison.")
        return run["result"]

    @app.get("/v1/projects/{project_id}/diagnostic-runs/{run_id}/report")
    def diagnostic_report(project_id: str, run_id: str):
        result = completed_diagnostic(project_id, run_id)
        return Response(json.dumps(result["report"], indent=2), media_type="application/json", headers={
            "Content-Disposition": 'attachment; filename="yoinkfont-diagnostics.json"',
            "X-Content-Type-Options": "nosniff",
        })

    @app.get("/v1/projects/{project_id}/diagnostic-runs/{run_id}/assets/{name}")
    def diagnostic_asset(project_id: str, run_id: str, name: Literal["mask", "original.woff2", "rerun.woff2"]):
        project = lookup_project(database, project_id)
        if project["deleted_source"] or project["expires"] <= time():
            raise HTTPException(410, "The diagnostic images and specimen fonts have expired or were removed.")
        completed_diagnostic(project_id, run_id)
        payload = database.asset(project_id, diagnostic_asset_name(run_id, name))
        if payload is None:
            raise HTTPException(404, "This diagnostic asset is unavailable.")
        mime = "image/png" if name == "mask" else "font/woff2"
        return Response(payload, media_type=mime, headers={"X-Content-Type-Options": "nosniff"})

    @app.get("/v1/projects/{project_id}/assets/{asset_name}")
    def asset(project_id: str, asset_name: str, revision: Annotated[int | None, Query(ge=0)] = None):
        row = lookup_project(database, project_id)
        if asset_name == "automatic":
            payload = database.automatic_woff2(project_id)
            if payload is None:
                if row["deleted_source"] or row["expires"] <= time():
                    raise HTTPException(410, "The automatic font requires the original ink mask.")
                extraction = database.automatic_extraction(project_id)
                mask = database.asset(project_id, "mask")
                if extraction is None or mask is None:
                    raise HTTPException(404, "The automatic extraction is unavailable.")
                try:
                    payload = compile_automatic_woff2(mask, extraction, f"Yoinkfont {project_id[:12]}")
                except ValueError as exc:
                    raise HTTPException(422, "The automatic extraction has no usable font.") from exc
            return Response(payload, media_type="font/woff2", headers={
                "X-Content-Type-Options": "nosniff",
                "X-Yoinkfont-Line-Height": str(font_line_height(payload)),
            })
        storage_name = asset_name
        if asset_name in PHOTOS[1:]:
            if row["deleted_source"] or row["expires"] <= time():
                raise HTTPException(410, "The photo and its processed images have expired.")
            mime, extension = "image/png", "png"
        elif asset_name in ("ttf", "woff2", "reference"):
            extension = "woff2" if asset_name == "reference" else asset_name
            mime = f"font/{extension}"
            storage_name = font_asset_name(asset_name, row["revision"] if revision is None else revision)
        else:
            raise HTTPException(404, "Asset not found.")
        payload = database.asset(project_id, storage_name)
        if payload is None:
            raise HTTPException(404, "Asset not found.")
        headers = {"X-Content-Type-Options": "nosniff"}
        if asset_name in {"ttf", "woff2"}:
            headers["Content-Disposition"] = f'inline; filename="yoinkfont-{project_id[:12]}.{extension}"'
        return Response(payload, media_type=mime, headers=headers)

    @app.delete("/v1/projects/{project_id}/source-image", status_code=204)
    def delete_source(project_id: str):
        lookup_project(database, project_id)
        database.delete(project_id, source_only=True)

    @app.delete("/v1/projects/{project_id}", status_code=204)
    def delete_project(project_id: str):
        lookup_project(database, project_id)
        database.delete(project_id, source_only=False)

    return app


def public_review(review: dict) -> dict:
    for slot in review["glyphs"]:
        slot.pop("scale_crop", None)
        for candidate in (*slot["candidates"], *slot.get("excluded_candidates", [])):
            candidate.pop("outline", None)
            candidate.pop("scale_candidate", None)
    return review


def parse_footers(value: str) -> list[str]:
    selected = value.split(",") if value else []
    try:
        expected_text(selected)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return selected


def lookup_project(store: Store, project_id: str) -> dict:
    row = store.project(project_id)
    if row is None:
        raise HTTPException(404, "Project not found.")
    return row


def app():
    return create_app()
