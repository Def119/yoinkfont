from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from math import cos, radians, sin, tan
from string import ascii_letters, digits
import sys

import pytest
from fastapi.testclient import TestClient
from fontTools.pens.areaPen import AreaPen
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw

from yoinkfont import __version__
from yoinkfont.api import create_app
from yoinkfont.cli import main as cli_main
from yoinkfont.fixture import sample_page
from yoinkfont.kerning import DEFAULT_KERNING_BUNDLES
from yoinkfont.preprocess import png
from yoinkfont.prompts import PROMPT_ID
from yoinkfont.store import Store
from yoinkfont import worker
from yoinkfont.worker import run_next
from test_core import alternate_x_fixture, damaged_x_fixture, quick_join_fixture


def test_sample_uses_normal_upload_job_and_exports_both_formats(tmp_path):
    store = Store(tmp_path)
    with TestClient(create_app(store)) as client:
        assert "Handwriting testbed" in client.get("/").text
        fixture = client.get("/v1/sample")
        response = client.post("/v1/projects", files={
            "image": ("generated-sample.png", fixture.content, "image/png")})
        assert response.status_code == 202
        project = response.json()["project_id"]
        status = response.json()["status_url"]
        assert client.get(status).json()["status"] == "queued"
        assert store.claim()
        store.recover()
        assert run_next(store)
        assert client.get(status).json()["status"] == "succeeded"
        assert store.asset(project, "upload") is None
        base = f"/v1/projects/{project}"
        assert client.get(base + "/assets/mask").headers["cache-control"] == "no-store"
        assert len(client.get(base + "/glyphs").json()["glyphs"]) == 34
        compiled = client.post(base + "/compile").json()
        assert client.post(base + "/compile").json() == compiled
        assert run_next(store)
        assert client.get(compiled["status_url"]).json()["result"]["reference"]["sizes"]["woff2"] > 0
        assert client.get(base + "/assets/woff2").content[:4] == b"wOF2"
        assert client.get(base + "/assets/ttf").content[:4] == b"\0\1\0\0"
        assert client.delete(base + "/source-image").status_code == 204
        assert client.get(base + "/assets/mask").status_code == 410
        assert client.get(base + "/assets/woff2").status_code == 200
        assert client.delete(base).status_code == 204
        assert client.get(base + "/assets/woff2").status_code == 404


def test_bad_upload_and_expiry(tmp_path):
    store = Store(tmp_path)
    with TestClient(create_app(store)) as client:
        assert client.post("/v1/projects", headers={"Origin": "https://example.invalid"},
                           files={"image": ("page.png", b"invalid")}).status_code == 403
        response = client.post("/v1/projects", files={"image": ("page.png", b"invalid")}).json()
        assert run_next(store)
        failed = client.get(response["status_url"]).json()
        assert failed["status"] == "failed"
        assert "readable JPEG" in failed["error"]
        expired = client.post("/v1/projects", files={"image": ("page.png", b"invalid")}).json()
        with store.connect() as db:
            db.execute("UPDATE projects SET expires=0 WHERE id=?", (expired["project_id"],))
        store.purge_expired()
        assert run_next(store)
        assert "expired" in client.get(expired["status_url"]).json()["error"]
        assert store.asset(expired["project_id"], "upload") is None


def test_retried_upload_reuses_its_project_and_job(tmp_path):
    store = Store(tmp_path)
    app = create_app(store)
    photo = sample_page()[0]
    files = {"image": ("generated-sample.png", photo, "image/png")}
    headers = {"Idempotency-Key": "upload-retry-fixture"}

    def upload():
        with TestClient(app) as client:
            response = client.post("/v1/projects", files=files, headers=headers)
            assert response.status_code == 202
            return response.json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, retry = pool.map(lambda _: upload(), range(2))
    assert retry == first
    assert run_next(store)
    assert not run_next(store)
    assert upload() == first

    with TestClient(app) as client:
        conflict = client.post("/v1/projects", files=files, headers=headers, data={"footers": "capitals"})
        assert conflict.status_code == 409
        assert "different photo or prompt" in conflict.json()["detail"]
        different = client.post("/v1/projects", files={"image": ("page.png", b"other photo", "image/png")}, headers=headers)
        assert different.status_code == 409
        independent = client.post("/v1/projects", files=files).json()
        assert independent["project_id"] != first["project_id"]
        assert independent["job_id"] != first["job_id"]
        reviewed = client.get("/v1/projects/" + first["project_id"]).json()
        assert "upload_key" not in reviewed and "upload_fingerprint" not in reviewed


def test_expiry_during_compilation_preserves_edits_and_previous_exports(tmp_path, monkeypatch):
    store = Store(tmp_path)
    app = create_app(store)
    with TestClient(app) as client, TestClient(app) as second_client:
        photo = sample_page()[0]
        posted = client.post("/v1/projects", files={"image": ("page.png", photo, "image/png")}).json()
        assert run_next(store)
        project = posted["project_id"]
        base = "/v1/projects/" + project
        published = client.post(base + "/compile?revision=0").json()
        assert run_next(store)
        previous = {ext: client.get(base + f"/assets/{ext}?revision=0").content for ext in ("ttf", "woff2")}

        slot = next(slot for slot in client.get(base + "/glyphs").json()["glyphs"] if slot["character"] == "x")
        edit = {"candidate_id": slot["selected"], "revision": 0, "metrics": {"baseline_shift": 70}}
        saved = client.patch(base + "/glyphs/120/metrics", json=edit).json()
        assert saved["revision"] == 1
        assert second_client.patch(base + "/glyphs/120/metrics", json={
            **edit, "metrics": {"baseline_shift": -20},
        }).status_code == 409
        pending = client.post(base + "/compile?revision=1").json()
        actual_compile = worker.compile_font

        def expire_after_compiling(*args, **kwargs):
            result = actual_compile(*args, **kwargs)
            assert store.job(pending["job_id"])["status"] == "running"
            assert set(result[0]) == {"ttf", "woff2"}
            with store.connect() as db:
                db.execute("UPDATE projects SET expires=0 WHERE id=?", (project,))
            return result

        monkeypatch.setattr(worker, "compile_font", expire_after_compiling)
        assert run_next(store)
        interrupted = client.get(pending["status_url"]).json()
        assert interrupted["status"] == "failed"
        assert "expired" in interrupted["error"]
        state = client.get(base).json()
        assert state["source_available"] is False
        assert state["revision"] == 1
        assert state["last_compiled"] == {"id": published["job_id"], "revision": 0}
        retained = client.get(base + "/glyphs").json()
        assert retained == saved
        assert client.patch(base + "/glyphs/120/metrics", json={**edit, "revision": 1}).status_code == 410
        assert client.patch(base + "/settings", json={"revision": 1, "settings": {"weight": 8}}).status_code == 410
        for ext, content in previous.items():
            assert client.get(base + f"/assets/{ext}?revision=1").status_code == 404
            assert client.get(base + f"/assets/{ext}?revision=0").content == content
        store.purge_expired()
        assert store.asset(project, "mask") is None
        assert client.get(base + "/assets/mask").status_code == 410


def test_deletion_cascades_assets_and_jobs_and_scopes_diagnostic_urls(tmp_path):
    store = Store(tmp_path)
    with TestClient(create_app(store)) as client:
        photo = sample_page()[0]
        files = {"image": ("page.png", photo, "image/png")}
        first, other = [client.post("/v1/projects", files=files).json() for _ in range(2)]
        assert run_next(store) and run_next(store)
        base = "/v1/projects/" + first["project_id"]
        unrelated = "/v1/projects/" + other["project_id"]
        compiled = client.post(base + "/compile?revision=0").json()
        assert run_next(store)
        diagnostic = client.post(base + "/diagnostic-runs",
                                 json={"revision": 0, "min_local_contrast": 8}).json()
        assert run_next(store)
        run_suffix = "/diagnostic-runs/" + diagnostic["run_id"]
        for suffix in ("/report", "/assets/mask", "/assets/rerun.woff2"):
            assert client.get(base + run_suffix + suffix).status_code == 200
            assert client.get(unrelated + run_suffix + suffix).status_code == 404
        assert client.get(unrelated + "/assets/woff2").status_code == 404
        assert client.delete(base).status_code == 204
        for path in (base, base + "/assets/woff2", base + run_suffix + "/report",
                     base + run_suffix + "/assets/mask", first["status_url"], compiled["status_url"],
                     diagnostic["status_url"]):
            assert client.get(path).status_code == 404
        with store.connect() as db:
            assert db.execute("SELECT COUNT(*) FROM assets WHERE project=?", (first["project_id"],)).fetchone()[0] == 0
            assert db.execute("SELECT COUNT(*) FROM jobs WHERE project=?", (first["project_id"],)).fetchone()[0] == 0
        assert client.get(unrelated + "/assets/mask").status_code == 200


def test_save_candidate_preserves_automatic_result_and_exports_reviewed_revision(tmp_path):
    store = Store(tmp_path)
    with TestClient(create_app(store)) as client:
        image, _ = damaged_x_fixture()
        upload = client.post("/v1/projects", files={"image": ("damaged-x.png", image, "image/png")}).json()
        assert run_next(store)
        base = "/v1/projects/" + upload["project_id"]
        glyph_url = base + "/glyphs"
        edit_url = glyph_url + "/120"
        original = client.get(glyph_url).json()
        x = next(slot for slot in original["glyphs"] if slot["character"] == "x")
        automatic, broken = x["candidates"]

        first = client.post(base + "/compile?revision=0").json()
        assert run_next(store)
        original_font = client.get(base + "/assets/ttf?revision=0").content
        wrong_slot = client.patch(glyph_url + "/101", json={"candidate_id": broken["id"], "revision": 0})
        assert wrong_slot.status_code == 422

        changed = client.patch(edit_url, json={"candidate_id": broken["id"], "revision": 0})
        assert changed.status_code == 200
        reviewed = changed.json()
        assert reviewed["revision"] == 1
        assert Store(tmp_path).glyphs(upload["project_id"]) == client.get(glyph_url).json() == reviewed
        new_x = next(slot for slot in reviewed["glyphs"] if slot["character"] == "x")
        assert new_x["automatic_selected"] == automatic["id"]
        assert new_x["selected"] == broken["id"]
        automatic_job = client.get(upload["status_url"]).json()["result"]["extraction"]
        assert next(slot for slot in automatic_job["glyphs"] if slot["character"] == "x")["selected"] == automatic["id"]
        assert client.patch(edit_url, json={"candidate_id": automatic["id"], "revision": 0}).status_code == 409
        assert client.post(base + "/compile?revision=0").status_code == 409
        assert client.get(base + "/assets/ttf").status_code == 404
        assert client.get(base + "/assets/ttf?revision=0").content == original_font
        assert client.get(base + "/assets/automatic").content == client.get(base + "/assets/woff2?revision=0").content

        second = client.post(base + "/compile?revision=1").json()
        assert second["job_id"] != first["job_id"]
        assert client.post(base + "/compile?revision=1").json() == second
        assert run_next(store)
        assert client.get(second["status_url"]).json()["result"]["revision"] == 1
        for extension in ("ttf", "woff2"):
            content = client.get(base + f"/assets/{extension}?revision=1").content
            with TTFont(BytesIO(content)) as font:
                assert font["glyf"][font.getBestCmap()[ord("x")]].numberOfContours > 1
        with TTFont(BytesIO(original_font)) as font:
            assert font["glyf"][font.getBestCmap()[ord("x")]].numberOfContours == 1

        assert client.patch(edit_url, json={"candidate_id": broken["id"], "revision": 1}).json() == reviewed
        assert client.post(base + "/compile").json() == second
        restored = client.patch(edit_url, json={"candidate_id": automatic["id"], "revision": 1}).json()
        assert restored["revision"] == 2
        assert next(slot for slot in restored["glyphs"] if slot["character"] == "x")["selected"] == automatic["id"]
        assert client.delete(base + "/source-image").status_code == 204
        assert client.patch(edit_url, json={"candidate_id": broken["id"], "revision": 2}).status_code == 410
        assert client.get(base + "/assets/ttf?revision=1").status_code == 200


def test_automatic_comparison_survives_a_first_compile_after_review(tmp_path):
    store = Store(tmp_path)
    with TestClient(create_app(store)) as client:
        image, _ = damaged_x_fixture()
        upload = client.post("/v1/projects", files={"image": ("damaged-x.png", image, "image/png")}).json()
        assert run_next(store)
        base = "/v1/projects/" + upload["project_id"]
        compare = base + "/assets/automatic"
        slot = next(slot for slot in client.get(base + "/glyphs").json()["glyphs"] if slot["character"] == "x")
        alternate = next(crop for crop in slot["candidates"] if crop["id"] != slot["selected"])
        edited = client.patch(base + "/glyphs/120", json={"candidate_id": alternate["id"], "revision": 0})
        assert edited.json()["revision"] == 1
        automatic = client.get(compare)
        assert automatic.status_code == 200
        assert client.get(base + "/assets/woff2?revision=0").status_code == 404
        assert len(client.get(base).json()["jobs"]) == 1

        compiled = client.post(base + "/compile?revision=1").json()
        assert run_next(store)
        assert client.get(compiled["status_url"]).json()["status"] == "succeeded"
        saved = client.get(compare).content
        reviewed = client.get(base + "/assets/woff2?revision=1").content
        with (TTFont(BytesIO(automatic.content)) as before, TTFont(BytesIO(saved)) as keep,
              TTFont(BytesIO(reviewed)) as after):
            hhea = before["hhea"]
            assert int(automatic.headers["X-Yoinkfont-Line-Height"]) == hhea.ascent - hhea.descent + hhea.lineGap
            assert before["glyf"]["uni0078"].numberOfContours == keep["glyf"]["uni0078"].numberOfContours == 1
            assert after["glyf"]["uni0078"].numberOfContours > 1
            assert list(before["glyf"]["uni0078"].coordinates) == list(keep["glyf"]["uni0078"].coordinates)
        assert client.delete(base + "/source-image").status_code == 204
        assert client.get(compare).content == saved
        assert client.get(base + "/assets/woff2").content == reviewed
        assert client.delete(base).status_code == 204
        assert client.get(compare).status_code == 404


def test_run_inspection_preserves_original_outline_and_extraction_metadata(tmp_path):
    store = Store(tmp_path)
    with TestClient(create_app(store)) as client:
        payload = client.get("/v1/sample").content
        created = client.post("/v1/projects", files={"image": ("page.png", payload, "image/png")}).json()
        assert run_next(store)
        job = client.get(created["status_url"]).json()
        result = job["result"]
        assert result["engine_version"] == __version__
        assert result["prompt_id"] == PROMPT_ID
        assert result["preprocessing_parameters"]["min_local_contrast"] > 0
        assert result["extraction"]["matching_parameters"]["min_word_gap_px"] > 0
        assert result["timings_ms"]["encode"] >= 0

        base = "/v1/projects/" + created["project_id"]
        slot = next(slot for slot in result["extraction"]["glyphs"] if slot["character"] == "x")
        glyph = base + "/glyphs/120"
        params = {"candidate_id": slot["selected"], "revision": 0}
        first = client.get(glyph + "/outline", params=params)
        assert first.status_code == 200
        assert first.headers["cache-control"] == "no-store"
        original = first.json()
        saved = client.patch(glyph + "/metrics", json={**params, "metrics": {"baseline_shift": 40}})
        assert saved.json()["revision"] == 1
        assert client.get(glyph + "/outline", params=params).status_code == 409
        params["revision"] = 1
        after = client.get(glyph + "/outline", params=params).json()
        before = client.get(glyph + "/outline", params={**params, "automatic": True}).json()
        assert original == before
        assert after["bounds"][1] - before["bounds"][1] == 40
        assert after["advance"] == before["advance"]
        assert client.get(glyph + "/outline", params={**params, "candidate_id": "unknown"}).status_code == 404
        assert client.get(created["status_url"]).json()["result"] == result

        assert client.delete(base + "/source-image").status_code == 204
        assert client.get(glyph + "/outline", params={**params, "automatic": True}).status_code == 410


def test_diagnostic_reruns_compare_without_overwriting_the_reviewed_project(tmp_path):
    store = Store(tmp_path)
    with TestClient(create_app(store)) as client:
        photo = client.get("/v1/sample").content
        upload = client.post("/v1/projects", files={"image": ("generated-sample.png", photo, "image/png")}).json()
        assert run_next(store)
        project_id = upload["project_id"]
        base = f"/v1/projects/{project_id}"
        runs = base + "/diagnostic-runs"
        original_mask = client.get(base + "/assets/mask").content
        slot = next(slot for slot in client.get(base + "/glyphs").json()["glyphs"] if slot["character"] == "x")
        edited = client.patch(base + "/glyphs/120/metrics", json={
            "revision": 0, "candidate_id": slot["selected"], "metrics": {"baseline_shift": 41},
        }).json()
        assert edited["revision"] == 1
        client.post(base + "/compile?revision=1").raise_for_status()
        assert run_next(store)
        reviewed_font = client.get(base + "/assets/woff2").content
        assert reviewed_font.startswith(b"wOF2")
        initial = client.get(runs).json()
        assert initial == {"original_contrast": 12, "runs": []}
        assert client.post(runs, json={"revision": 1, "min_local_contrast": 12}).status_code == 422
        assert client.post(runs, json={"revision": 0, "min_local_contrast": 8}).status_code == 409
        assert client.post(runs, json={"revision": 1, "min_local_contrast": 65}).status_code == 422
        choice = {"revision": 1, "min_local_contrast": 8}
        queued = client.post(runs, json=choice).json()
        assert client.post(runs, json=choice).json() == queued
        run = runs + "/" + queued["run_id"]
        assert client.get(run + "/report").status_code == 409
        assert run_next(store)
        completed = client.get(queued["status_url"]).json()
        assert completed["status"] == "succeeded", completed
        comparison = client.get(run + "/report")
        report = comparison.json()
        assert comparison.headers["content-disposition"] == 'attachment; filename="yoinkfont-diagnostics.json"'
        assert report["fixture_id"] == f"generated-print:{PROMPT_ID}"
        assert report["setting"] == {"name": "min_local_contrast", "original": 12,
                                     "original_recorded": True, "rerun": 8}
        assert report["review_revision_at_start"] == 1
        assert report["rerun"]["page_size_px"] == report["original"]["page_size_px"]
        assert report["rerun"]["ink_fraction"] > report["original"]["ink_fraction"]
        assert report["rerun"]["timings_ms"]["ink_mask"] >= 0
        assert report["original"]["specimen_font"]["available"] and report["rerun"]["specimen_font"]["available"]
        assert "words" not in report and "box" not in report["rerun"]
        rerun_mask = client.get(run + "/assets/mask").content
        assert rerun_mask.startswith(b"\x89PNG") and rerun_mask != original_mask
        for name in ("original.woff2", "rerun.woff2"):
            assert client.get(run + "/assets/" + name).content.startswith(b"wOF2")
        assert client.get(base + "/glyphs").json() == edited
        assert client.get(base + "/assets/woff2").content == reviewed_font
        assert client.get(base + "/assets/mask").content == original_mask
        assert [job["min_local_contrast"] for job in client.get(runs).json()["runs"]] == [8]

        pending = client.post(runs, json={**choice, "min_local_contrast": 20}).json()
        assert pending["run_id"] != queued["run_id"]
        with store.connect() as db:
            db.execute("UPDATE projects SET expires=0 WHERE id=?", (project_id,))
        assert run_next(store)
        assert client.get(pending["status_url"]).json()["status"] == "failed"
        store.purge_expired()
        with store.connect() as db:
            rows = db.execute("SELECT name FROM assets WHERE project=? AND name LIKE 'diagnostic:%'",
                              (project_id,)).fetchall()
        assert not rows
        assert client.get(run + "/assets/mask").status_code == 410
        assert client.get(run + "/assets/rerun.woff2").status_code == 410
        assert client.get(run + "/report").json() == report
        assert client.get(base + "/assets/woff2").content == reviewed_font


def test_faint_dot_is_lost_at_masking_and_cli_matches_api(tmp_path, monkeypatch):
    store = Store(tmp_path)
    with TestClient(create_app(store)) as client:
        fixture, annotations = sample_page(fixture="faint-dot")
        assert client.get("/v1/sample?fixture=faint-dot").content == fixture
        quick = next(word for word in annotations if word["text"] == "quick")
        dot = quick["letters"][2]["dot_box"]
        uploaded = client.post("/v1/projects", files={"image": ("generated-faint-dot.png", fixture, "image/png")}).json()
        assert run_next(store)
        base = "/v1/projects/" + uploaded["project_id"]
        baseline = client.get(base + "/glyphs").json()
        assert client.get(base).json()["sample_fixture"] == "faint-dot"
        original = client.get(base + "/assets/normalized").content
        with Image.open(BytesIO(original)) as normalized:
            assert normalized.crop(dot).getextrema()[0] < 220

        compiled = client.post(base + "/compile?revision=0").json()
        assert run_next(store)
        coverage = client.get(compiled["status_url"]).json()["result"]
        created = client.post(base + "/diagnostic-runs", json={"revision": 0, "min_local_contrast": 48}).json()
        assert run_next(store)
        rerun_job = client.get(created["status_url"]).json()
        assert rerun_job["status"] == "succeeded", rerun_job
        rerun = base + "/diagnostic-runs/" + created["run_id"]
        result = rerun_job["result"]
        assert result["report"]["fixture_id"] == f"generated-faint-dot:{PROMPT_ID}"
        original_mask = client.get(base + "/assets/mask").content
        rerun_mask = client.get(rerun + "/assets/mask").content
        with (Image.open(BytesIO(original_mask)) as original, Image.open(BytesIO(rerun_mask)) as changed):
            assert original.crop(dot).histogram()[0] > 0
            assert changed.crop(dot).histogram()[0] == 0
            for neighbor in (quick["letters"][1], quick["letters"][3]):
                assert original.crop(neighbor["box"]).histogram()[0] > changed.crop(neighbor["box"]).histogram()[0] > 0

        outputs = []
        for contrast, selected, path in (
            (12, {slot["character"]: slot["selected"] for slot in baseline["glyphs"]}, base + "/assets/woff2"),
            (48, result["glyph_selections"], rerun + "/assets/rerun.woff2"),
        ):
            output = tmp_path / f"cli-{contrast}"
            monkeypatch.setattr(sys, "argv", ["yoinkfont", "--sample", "faint-dot", "--min-local-contrast",
                                            str(contrast), "--out", str(output)])
            cli_main()
            cli = json.loads((output / "report.json").read_text(encoding="utf-8"))
            assert {slot["character"]: slot["selected"] for slot in cli["extraction"]["glyphs"]} == selected
            assert cli["font"]["characters"] == coverage["characters"]
            assert cli["page"]["preprocessing_parameters"]["min_local_contrast"] == contrast
            assert cli["page"]["fixture_id"] == result["report"]["fixture_id"]
            assert sum(cid is not None for cid in selected.values()) == result["report"]["rerun"]["selected_glyphs"]
            api_woff2 = client.get(path)
            assert api_woff2.status_code == 200
            with (TTFont(BytesIO(api_woff2.content)) as api_font, TTFont(output / "yoinkfont.ttf") as ttf,
                  TTFont(output / "yoinkfont.woff2") as woff2):
                for cli_font in (ttf, woff2):
                    assert cli_font.getBestCmap() == api_font.getBestCmap()
                    assert cli_font["hmtx"].metrics == api_font["hmtx"].metrics
                    assert cli_font.getTableData("GPOS") == api_font.getTableData("GPOS")
                    for name in api_font.getBestCmap().values():
                        assert cli_font["glyf"][name].getCoordinates(cli_font["glyf"]) == (
                            api_font["glyf"][name].getCoordinates(api_font["glyf"])
                        )
                shapes = {char: (api_font["glyf"][api_font.getBestCmap()[ord(char)]].numberOfContours,
                                 api_font["hmtx"][api_font.getBestCmap()[ord(char)]][0]) for char in "uic"}
                outputs.append(shapes)
        assert outputs[0]["i"][0] == 2 and outputs[1]["i"][0] == 1
        assert all(outputs[0][char] == outputs[1][char] for char in "uc")


def test_late_compile_cannot_publish_after_candidate_edit(tmp_path):
    store = Store(tmp_path)
    with TestClient(create_app(store)) as client:
        fixture = client.get("/v1/sample")
        upload = client.post("/v1/projects", files={"image": ("page.png", fixture.content, "image/png")}).json()
        assert run_next(store)
        base = "/v1/projects/" + upload["project_id"]
        stale = client.post(base + "/compile").json()
        claimed = store.claim()
        assert claimed["id"] == stale["job_id"]

        x = next(slot for slot in client.get(base + "/glyphs").json()["glyphs"] if slot["character"] == "x")
        assert client.patch(base + "/glyphs/120", json={
            "revision": 0, "candidate_id": x["candidates"][1]["id"],
        }).status_code == 200
        assert client.get(stale["status_url"]).json()["status"] == "failed"
        latest = client.post(base + "/compile").json()
        assert run_next(store)
        font = client.get(base + "/assets/woff2").content
        store.finish(claimed, {"woff2": b"stale"}, {"revision": 0})
        assert client.get(base + "/assets/woff2?revision=0").status_code == 404
        assert client.get(base + "/assets/woff2").content == font
        assert client.get(latest["status_url"]).json()["revision"] == 1


def test_exclude_and_restore_an_alternate_without_changing_the_default(tmp_path):
    store = Store(tmp_path)
    with TestClient(create_app(store)) as client:
        image = alternate_x_fixture()
        upload = client.post("/v1/projects", files={"image": ("alternate-x.png", image, "image/png")}).json()
        assert run_next(store)
        project = upload["project_id"]
        base = "/v1/projects/" + project
        glyph_url = base + "/glyphs"

        def x_slot(result):
            return next(slot for slot in result["glyphs"] if slot["character"] == "x")

        original = x_slot(client.get(glyph_url).json())
        selected, alternate = original["candidates"]
        assert original["alternates"] == [alternate["id"]]
        path = glyph_url + "/120/alternates/"
        alternate_path = path + alternate["id"]
        assert client.delete(path + selected["id"] + "?revision=0").status_code == 409
        first_compile = client.post(base + "/compile?revision=0").json()
        assert run_next(store)

        result = client.delete(alternate_path + "?revision=0")
        assert result.status_code == 200
        reviewed = result.json()
        assert reviewed["revision"] == 1
        assert x_slot(reviewed)["candidates"] == [selected]
        assert x_slot(reviewed)["alternates"] == []
        assert x_slot(reviewed)["excluded_candidates"] == [alternate]
        assert x_slot(reviewed)["selected"] == original["selected"]
        assert Store(tmp_path).glyphs(project) == reviewed
        assert client.delete(alternate_path + "?revision=1").json() == reviewed
        assert client.put(alternate_path + "?revision=0").status_code == 409
        assert client.patch(glyph_url + "/120", json={
            "candidate_id": alternate["id"], "revision": 1,
        }).status_code == 409
        automatic = client.get(upload["status_url"]).json()["result"]["extraction"]
        assert x_slot(automatic)["alternates"] == [alternate["id"]]

        assert client.get(base + "/assets/ttf").status_code == 404
        second_compile = client.post(base + "/compile?revision=1").json()
        assert second_compile["job_id"] != first_compile["job_id"]
        assert run_next(store)
        outlines = []
        for url in ("/assets/ttf?revision=0", "/assets/ttf?revision=1", "/assets/woff2?revision=1"):
            with TTFont(BytesIO(client.get(base + url).content)) as font:
                table = font["glyf"]
                outlines.append(table[font.getBestCmap()[ord("x")]].getCoordinates(table))
        assert outlines[0] == outlines[1] == outlines[2]

        restored = client.put(alternate_path + "?revision=1").json()
        assert restored["revision"] == 2
        assert x_slot(restored) == original
        assert client.put(alternate_path + "?revision=2").json() == restored


def test_recrop_validates_ink_and_exports_the_saved_bounds(tmp_path):
    store = Store(tmp_path)
    with TestClient(create_app(store)) as client:
        image = client.get("/v1/sample").content
        upload = client.post("/v1/projects", files={"image": ("page.png", image, "image/png")}).json()
        assert run_next(store)
        project = upload["project_id"]
        base = "/v1/projects/" + project
        glyph_url = base + "/glyphs"
        crop_url = glyph_url + "/120/crop"

        def x_slot(result):
            return next(slot for slot in result["glyphs"] if slot["character"] == "x")

        original = x_slot(client.get(glyph_url).json())
        selected, alternate = original["candidates"]
        left, top, right, bottom = selected["box"]
        box = [left, top + 4, right, bottom]
        for invalid in ([0, 0, 2, 2], [-1, top, right, bottom], [left, top, left, bottom],
                        [left, top + .1, right, bottom]):
            error = client.patch(crop_url, json={"revision": 0, "candidate_id": selected["id"], "box": invalid})
            assert error.status_code == 422
        initial = client.post(base + "/compile?revision=0").json()
        assert run_next(store)

        reviewed = client.patch(crop_url, json={"revision": 0, "candidate_id": selected["id"], "box": box})
        assert reviewed.status_code == 200
        revision = reviewed.json()
        assert revision["revision"] == 1
        assert Store(tmp_path).glyphs(project) == revision
        assert x_slot(revision)["selected"] == selected["id"]
        assert x_slot(revision)["candidates"] == [
            {**selected, "box": box, "automatic_box": selected["box"]}, alternate,
        ]
        assert x_slot(client.get(upload["status_url"]).json()["result"]["extraction"])["candidates"][0] == selected
        assert client.patch(crop_url, json={"revision": 0, "candidate_id": selected["id"], "box": None}).status_code == 409
        fresh = client.post(base + "/compile?revision=1").json()
        assert fresh["job_id"] != initial["job_id"]
        assert run_next(store)

        outlines = []
        for url in ("/assets/ttf?revision=0", "/assets/ttf?revision=1", "/assets/woff2?revision=1"):
            with TTFont(BytesIO(client.get(base + url).content)) as font:
                table = font["glyf"]
                outlines.append(table[font.getBestCmap()[ord("x")]].getCoordinates(table))
        assert outlines[0] != outlines[1] == outlines[2]

        reset = client.patch(crop_url, json={"revision": 1, "candidate_id": selected["id"], "box": None}).json()
        assert reset["revision"] == 2
        assert x_slot(reset) == original

        path = glyph_url + "/120/alternates/" + alternate["id"]
        assert client.delete(path + "?revision=2").status_code == 200
        request = {"revision": 3, "candidate_id": alternate["id"], "box": None}
        assert client.patch(crop_url, json=request).status_code == 409
        assert client.delete(base + "/source-image").status_code == 204
        assert client.patch(crop_url, json={**request, "candidate_id": selected["id"]}).status_code == 410


def test_recrop_seats_letter_after_removing_baseline_speck(tmp_path):
    store = Store(tmp_path)
    payload, annotations = sample_page()
    letter = next(word["letters"][0] for word in annotations if word["text"] == "box")
    left, _, _, ink_bottom = letter["box"]
    with Image.open(BytesIO(payload)) as image:
        ImageDraw.Draw(image).rectangle((left + 1, ink_bottom + 3, left + 3, ink_bottom + 4), fill="#182a40")
        payload = png(image)

    with TestClient(create_app(store)) as client:
        upload = client.post("/v1/projects", files={"image": ("speck.png", payload, "image/png")}).json()
        assert run_next(store)
        project = upload["project_id"]
        base = "/v1/projects/" + project

        def slot(result, character):
            return next(item for item in result["glyphs"] if item["character"] == character)

        b = slot(client.get(base + "/glyphs").json(), "b")
        original, *alternates = b["candidates"]
        assert b["selected"] == original["id"]
        assert original["baseline"] > ink_bottom
        box = [*original["box"][:3], ink_bottom]
        with store.connect() as db:
            db.execute("UPDATE projects SET revision=1, crop_boxes=? WHERE id=?",
                       (json.dumps({original["id"]: box}), project))

        legacy = slot(client.get(base + "/glyphs").json(), "b")["candidates"][0]
        assert legacy["crop_baseline_pending"]
        assert legacy["baseline"] == original["baseline"]
        assert client.post(base + "/compile?revision=1").status_code == 202
        assert run_next(store)

        response = client.patch(base + "/glyphs/98/crop", json={
            "candidate_id": original["id"], "revision": 1, "box": box,
        })
        assert response.status_code == 200
        corrected = response.json()
        assert corrected["revision"] == 2
        assert slot(corrected, "b")["candidates"] == [
            {**original, "box": box, "automatic_box": original["box"],
             "baseline": ink_bottom, "automatic_baseline": original["baseline"]}, *alternates,
        ]
        assert client.post(base + "/compile?revision=2").status_code == 202
        assert run_next(store)
        minimums = []
        for revision in (1, 2):
            with TTFont(BytesIO(client.get(base + f"/assets/ttf?revision={revision}").content)) as font:
                minimums.append(font["glyf"][font.getBestCmap()[ord("b")]].yMin)
        assert minimums[0] > minimums[1] == 0

        q = slot(corrected, "q")["candidates"][0]
        adjusted = [*q["box"][:3], q["box"][3] - 2]
        response = client.patch(base + "/glyphs/113/crop", json={
            "candidate_id": q["id"], "revision": 2, "box": adjusted,
        })
        assert response.status_code == 200
        assert slot(response.json(), "q")["candidates"][0]["baseline"] == q["baseline"]


def test_adjust_glyph_metrics_preserves_revision_and_exports_geometry(tmp_path):
    store = Store(tmp_path)
    with TestClient(create_app(store)) as client:
        image = client.get("/v1/sample").content
        upload = client.post("/v1/projects", files={"image": ("page.png", image, "image/png")}).json()
        assert run_next(store)
        project = upload["project_id"]
        base = "/v1/projects/" + project
        metrics_url = base + "/glyphs/120/metrics"
        original = client.get(base + "/glyphs").json()
        slot = next(item for item in original["glyphs"] if item["character"] == "x")
        selected = slot["selected"]

        def adjust(revision, metrics):
            return client.patch(metrics_url, json={
                "revision": revision, "candidate_id": selected, "metrics": metrics,
            })

        def preview(revision, metrics):
            return client.post(metrics_url + "/preview", json={
                "revision": revision, "candidate_id": selected, "metrics": metrics,
            })

        def compile_revision(revision):
            job = client.post(base + f"/compile?revision={revision}")
            assert job.status_code == 202
            assert run_next(store)
            assert client.get(job.json()["status_url"]).json()["status"] == "succeeded"

        def outline(character, extension, revision):
            data = client.get(base + f"/assets/{extension}?revision={revision}").content
            with TTFont(BytesIO(data)) as font:
                name = font.getBestCmap()[ord(character)]
                table = font["glyf"]
                glyph = table[name]
                return list(glyph.getCoordinates(table)[0]), font["hmtx"][name], glyph.xMax

        compile_revision(0)
        before = outline("x", "ttf", 0)
        assert adjust(0, {"scale_percent": 0}).status_code == 422
        offsets = {"baseline_shift": 80, "left_spacing": 20, "right_spacing": 30}
        jobs = client.get(base).json()["jobs"]
        result = preview(0, offsets)
        assert result.status_code == 200, result.text
        reference, draft = result.json()["saved"], result.json()["draft"]
        assert draft["bounds"] == [edge + offset for edge, offset in zip(
            reference["bounds"], (20, 80, 20, 80), strict=True
        )]
        assert draft["advance"] == reference["advance"] + 50
        assert draft["path"] != reference["path"]
        assert client.get(base + "/glyphs").json() == original
        assert client.get(base).json()["jobs"] == jobs

        saved = adjust(0, offsets).json()
        assert saved["revision"] == 1
        assert Store(tmp_path).glyphs(project) == saved
        assert adjust(0, None).status_code == 409
        assert preview(0, offsets).status_code == 409
        automatic = client.get(upload["status_url"]).json()["result"]["extraction"]
        automatic_x = next(item for item in automatic["glyphs"] if item["character"] == "x")
        assert automatic_x["selected"] == selected
        assert all("metrics" not in crop for crop in automatic_x["candidates"])
        compile_revision(1)
        moved = outline("x", "ttf", 1)
        assert moved[0] == [(x + 20, y + 80) for x, y in before[0]]
        assert moved[1] == (before[1][0] + 50, before[1][1] + 20)
        assert moved == outline("x", "woff2", 1)

        metrics = {**offsets, "scale_percent": 125, "clockwise_degrees": 20}
        combined_preview = preview(1, metrics).json()
        assert combined_preview["saved"] == draft
        saved = adjust(1, metrics).json()
        assert saved["revision"] == 2
        assert adjust(2, metrics).json() == saved
        compile_revision(2)
        shaped = outline("x", "ttf", 2)
        assert shaped == outline("x", "woff2", 2)
        for extension in ("ttf", "woff2"):
            data = client.get(base + f"/assets/{extension}?revision=2").content
            with TTFont(BytesIO(data)) as font:
                name = font.getBestCmap()[ord("x")]
                table = font["glyf"]
                glyph = table[name]
                pen = SVGPathPen(None)
                glyph.draw(pen, table)
                assert combined_preview["draft"] == {
                    "path": pen.getCommands(),
                    "bounds": [glyph.xMin, glyph.yMin, glyph.xMax, glyph.yMax],
                    "advance": font["hmtx"][name][0],
                }
        assert shaped[1][1] == before[1][1] + 20
        assert shaped[1][0] - shaped[2] == 65
        c, s = cos(radians(20)), sin(radians(20))
        expected = []
        for x, y in before[0]:
            x -= before[1][1]
            expected.append((1.25 * (c * x + s * y), 1.25 * (-s * x + c * y) + 80))
        left = min(x for x, _ in expected)
        assert len(shaped[0]) == len(expected)
        for (x, y), (expected_x, expected_y) in zip(shaped[0], expected, strict=True):
            assert x == pytest.approx(expected_x - left + moved[1][1], abs=1)
            assert y == pytest.approx(expected_y, abs=.5)
        assert outline("q", "ttf", 0) == outline("q", "ttf", 2)

        assert adjust(2, None).json()["revision"] == 3
        compile_revision(3)
        assert outline("x", "ttf", 3) == before


def test_replace_glyph_from_image_and_drawing(tmp_path):
    store = Store(tmp_path)
    with TestClient(create_app(store)) as client:
        payload, annotations = sample_page()
        with Image.open(BytesIO(payload)) as sample:
            every = next(word for word in annotations if word["text"] == "Every")
            left, top, right, bottom = every["letters"][0]["box"]
            ImageDraw.Draw(sample).rectangle((left, top, right - 1, bottom - 1), fill=sample.getpixel((0, 0)))
            upload = client.post("/v1/projects", files={"image": ("missing-e.png", png(sample), "image/png")})
        assert upload.status_code == 202
        assert run_next(store)
        project_id = upload.json()["project_id"]
        base = f"/v1/projects/{project_id}"
        glyphs = base + "/glyphs"
        original = client.get(glyphs).json()

        def slot(reviewed, character):
            return next(item for item in reviewed["glyphs"] if item["character"] == character)

        def compile_revision(revision):
            queued = client.post(base + "/compile", params={"revision": revision})
            assert queued.status_code == 202
            assert run_next(store)
            job = client.get(queued.json()["status_url"]).json()
            assert job["status"] == "succeeded", job["error"]
            return job["result"]

        def outline(character, extension, revision):
            content = client.get(base + f"/assets/{extension}", params={"revision": revision}).content
            with TTFont(BytesIO(content)) as font:
                name = font.getBestCmap()[ord(character)]
                glyph = font["glyf"][name]
                pen = SVGPathPen(None)
                glyph.draw(pen, font["glyf"])
                return pen.getCommands(), font["hmtx"][name]

        assert slot(original, "E")["selected"] is None
        assert compile_revision(0)["characters"]["E"] == "missing"
        before = outline("q", "ttf", 0)
        auto_x = slot(original, "x")["selected"]
        image = Image.new("RGBA", (120, 120))
        draw = ImageDraw.Draw(image)
        draw.line([(22, 24), (99, 96)], width=8, fill="navy")
        draw.line([(96, 22), (24, 98)], width=8, fill="navy")
        replacement_image = {"image": ("x.png", png(image), "image/png")}
        x_url = glyphs + "/120"
        updated = client.put(x_url + "/replace", data={"revision": 0}, files=replacement_image)
        assert updated.status_code == 200, updated.text
        reviewed = updated.json()
        assert reviewed["revision"] == 1
        replacement = next(crop for crop in slot(reviewed, "x")["candidates"] if crop.get("replacement"))
        assert replacement == {"replacement": "image", "id": "manual-120"}
        assert slot(reviewed, "x")["automatic_selected"] == auto_x
        assert client.put(x_url + "/replace", data={"revision": 1}, files=replacement_image).json() == reviewed
        assert client.put(x_url + "/replace", data={"revision": 0}, files=replacement_image).status_code == 409
        assert client.get(glyphs).json() == reviewed
        assert client.get(upload.json()["status_url"]).json()["result"]["extraction"]["glyphs"] == [
            {key: value for key, value in item.items() if key != "automatic_selected"}
            for item in original["glyphs"]
        ]

        e_url = glyphs + "/69"
        invalid = client.put(e_url + "/replace", data={"revision": 1, "strokes": "[[[-1,173]]]"})
        assert invalid.status_code == 422
        blank = client.put(e_url + "/replace", data={"revision": 1},
                           files={"image": ("blank.png", png(Image.new("L", (120, 120), 255)))})
        assert blank.status_code == 422
        assert client.get(glyphs).json()["revision"] == 1
        stale = client.post(base + "/compile", params={"revision": 1}).json()
        claimed = store.claim()
        assert claimed["id"] == stale["job_id"]
        strokes = [[[150, 31], [91, 31], [91, 171], [155, 171]], [[91, 99], [142, 99]]]
        added = client.put(e_url + "/replace", data={"revision": 1, "strokes": json.dumps(strokes)})
        assert added.status_code == 200, added.text
        assert client.get(stale["status_url"]).json()["status"] == "failed"
        store.finish(claimed, {"woff2": b"stale"})
        assert client.get(base + "/assets/woff2", params={"revision": 1}).status_code == 404
        assert slot(added.json(), "E")["selected"] == "manual-69"
        assert slot(added.json(), "E")["automatic_selected"] is None
        preview = client.post(x_url + "/metrics/preview",
                              json={"candidate_id": "manual-120", "revision": 2, "metrics": {}})
        assert preview.status_code == 200, preview.text
        report = compile_revision(2)
        assert report["characters"]["x"] == report["characters"]["E"] == "replaced"
        for extension in ("ttf", "woff2"):
            path, (advance, _) = outline("x", extension, 2)
            assert preview.json()["draft"]["path"] == path
            assert preview.json()["draft"]["advance"] == advance
            assert outline("E", extension, 2)[0]
            assert outline("q", extension, 2) == before

        restored = client.patch(x_url, json={"revision": 2, "candidate_id": auto_x})
        assert restored.json()["revision"] == 3
        assert compile_revision(3)["characters"]["x"] == "extracted"
        assert outline("x", "ttf", 3) == outline("x", "ttf", 0)
        assert client.delete(base + "/source-image").status_code == 204
        assert client.get(base + "/assets/ttf", params={"revision": 2}).status_code == 200
        assert client.put(x_url + "/replace", data={"revision": 3}, files=replacement_image).status_code == 410


def test_font_settings_preview_matches_exports_and_saves_a_revision(tmp_path):
    store = Store(tmp_path)
    with TestClient(create_app(store)) as client:
        image = client.get("/v1/sample").content
        upload = client.post("/v1/projects", files={"image": ("page.png", image, "image/png")}).json()
        assert run_next(store)
        project = "/v1/projects/" + upload["project_id"]
        settings_url = project + "/settings"
        original = client.get(project + "/glyphs").json()
        defaults = {"t_kerning": -80, "kerning_bundles": DEFAULT_KERNING_BUNDLES}
        assert client.get(project).json()["font_settings"] == defaults

        def preview(settings):
            response = client.post(settings_url + "/preview", json={"revision": 0, "settings": settings})
            assert response.status_code == 200, response.text
            assert response.headers["cache-control"] == "no-store"
            return response

        def measurements(content, character):
            with TTFont(BytesIO(content)) as font:
                name = font.getBestCmap()[ord(character)]
                glyph = font["glyf"][name]
                area_pen = AreaPen(None)
                glyph.draw(area_pen, font["glyf"])
                return (
                    list(glyph.getCoordinates(font["glyf"])[0]),
                    font["hmtx"][name][0],
                    glyph.numberOfContours,
                    abs(area_pen.value),
                )

        neutral = preview({}).content
        before = measurements(neutral, "o")
        for weight in (-18, 18):
            weighted = measurements(preview({"weight": weight}).content, "o")
            assert weighted[2] == before[2] == 2
            assert (weighted[3] - before[3]) * weight > 0
        slanted = measurements(preview({"slant_degrees": 12}).content, "o")
        assert slanted[0] != before[0]
        for (x, y), (leaning_x, leaning_y) in zip(before[0], slanted[0], strict=True):
            assert leaning_y == y
            assert leaning_x == pytest.approx(x + y * tan(radians(12)), abs=.5)
        settings = {"weight": 18, "letter_spacing": 55, "line_height_percent": 150, "slant_degrees": 12}
        styled = preview(settings)
        narrow = preview({**settings, "letter_spacing": 0, "line_height_percent": 85})
        assert measurements(styled.content, "o")[1] == measurements(narrow.content, "o")[1] + 55
        assert measurements(styled.content, " ")[1] == measurements(narrow.content, " ")[1]
        assert int(styled.headers["X-Yoinkfont-Line-Height"]) > int(narrow.headers["X-Yoinkfont-Line-Height"])
        assert client.get(project + "/glyphs").json() == original
        assert len(client.get(project).json()["jobs"]) == 1
        assert client.patch(settings_url, json={"revision": 0, "settings": {"weight": 50}}).status_code == 422

        stale = client.post(project + "/compile?revision=0").json()
        claimed = store.claim()
        assert claimed["id"] == stale["job_id"]
        saved = client.patch(settings_url, json={"revision": 0, "settings": settings})
        persisted = {**settings, **defaults}
        assert saved.json() == {"revision": 1, "font_settings": persisted}
        assert client.get(stale["status_url"]).json()["status"] == "failed"
        assert client.patch(settings_url, json={"revision": 0, "settings": {}}).status_code == 409
        assert client.post(settings_url + "/preview", json={"revision": 0, "settings": {}}).status_code == 409
        assert client.patch(settings_url, json={"revision": 1, "settings": settings}).json() == saved.json()
        assert client.get(project).json()["font_settings"] == persisted
        assert client.get(project + "/glyphs").json()["glyphs"] == original["glyphs"]

        queued = client.post(project + "/compile?revision=1").json()
        assert run_next(store)
        report = client.get(queued["status_url"]).json()["result"]
        assert report["settings"] == persisted
        for extension in ("ttf", "woff2"):
            content = client.get(project + f"/assets/{extension}?revision=1").content
            for character in ("o", "q", "i", " "):
                assert measurements(content, character) == measurements(styled.content, character)
            with TTFont(BytesIO(content)) as font:
                hhea, os2 = font["hhea"], font["OS/2"]
                assert font["post"].italicAngle == -12
                assert (hhea.ascent, hhea.descent, hhea.lineGap) == (
                    os2.sTypoAscender, os2.sTypoDescender, os2.sTypoLineGap,
                )
                assert hhea.ascent - hhea.descent + hhea.lineGap == int(styled.headers["X-Yoinkfont-Line-Height"])
                assert os2.fsSelection & 0x80
        reset = client.patch(settings_url, json={"revision": 1, "settings": {}})
        assert reset.json() == {"revision": 2, "font_settings": defaults}
        restored = client.post(project + "/compile?revision=2").json()
        assert run_next(store)
        assert client.get(restored["status_url"]).json()["result"]["settings"] == defaults
        assert measurements(client.get(project + "/assets/ttf?revision=2").content, "o") == before
        assert client.delete(project + "/source-image").status_code == 204
        assert client.patch(settings_url, json={"revision": 2, "settings": {}}).status_code == 410


def test_pair_kerning_previews_exports_and_overrides_the_default_bundle(tmp_path):
    store = Store(tmp_path)
    with TestClient(create_app(store)) as client:
        image = client.get("/v1/sample").content
        upload = client.post("/v1/projects", files={"image": ("page.png", image, "image/png")}).json()
        assert run_next(store)
        project = "/v1/projects/" + upload["project_id"]
        settings_url = project + "/settings"

        def compile_revision(revision):
            queued = client.post(project + "/compile", params={"revision": revision}).json()
            assert run_next(store)
            job = client.get(queued["status_url"]).json()
            assert job["status"] == "succeeded", job["error"]
            return job["result"]

        def pairs(font):
            if "GPOS" not in font:
                return {}
            cmap = {name: chr(codepoint) for codepoint, name in font.getBestCmap().items()}
            table = font["GPOS"].table
            features = table.FeatureList.FeatureRecord
            assert [feature.FeatureTag for feature in features] == ["kern"]
            result = {}
            for index in features[0].Feature.LookupListIndex:
                lookup = table.LookupList.Lookup[index]
                assert lookup.LookupType == 2
                for subtable in lookup.SubTable:
                    assert subtable.Format == 1
                    assert subtable.ValueFormat1 == 4 and subtable.ValueFormat2 == 0
                    for left, pair_set in zip(subtable.Coverage.glyphs, subtable.PairSet, strict=True):
                        for entry in pair_set.PairValueRecord:
                            result[cmap[left] + cmap[entry.SecondGlyph]] = entry.Value1.XAdvance
            return result

        def geometry(font, character):
            name = font.getBestCmap()[ord(character)]
            glyph = font["glyf"][name]
            return glyph.getCoordinates(font["glyf"])[0], font["hmtx"][name]

        for invalid in ({"T": -80}, {"T ": -80}, {"To": -201}, {"To": "-80"}):
            result = client.patch(settings_url, json={"revision": 0, "settings": {"kerning": invalid}})
            assert result.status_code == 422
        assert compile_revision(0)["kerning"]["To"] == -80
        state = client.get(project).json()
        settings = {"letter_spacing": 24, "kerning": {"To": -100, "aj": 35, "Zq": 30, "oo": 0}}
        draft = client.post(settings_url + "/preview", json={"revision": 0, "settings": settings})
        assert draft.status_code == 200
        bundle = json.loads(draft.headers["X-Yoinkfont-Kerning-Bundle"])
        assert bundle["To"] == -80
        assert all(char not in bundle for char in ("Tb", "Tk", "Tl", "pa"))
        bundles = json.loads(draft.headers["X-Yoinkfont-Kerning-Bundles"])
        automatic = {pair: amount for group in bundles.values() for pair, amount in group.items() if amount}
        expected = {**automatic, "To": -100, "aj": 35}
        assert json.loads(draft.headers["X-Yoinkfont-Kerning"]) == expected
        assert client.get(project).json() == state
        neutral = client.post(settings_url + "/preview", json={
            "revision": 0, "settings": {"letter_spacing": 24, "t_kerning": 0, "kerning_bundles": {}},
        })
        with TTFont(BytesIO(draft.content)) as preview, TTFont(BytesIO(neutral.content)) as baseline:
            assert pairs(preview) == expected
            assert pairs(baseline) == {}
            for character in "Toaj":
                assert geometry(preview, character) == geometry(baseline, character)

        saved = client.patch(settings_url, json={"revision": 0, "settings": settings})
        stored = saved.json()["font_settings"]
        assert saved.json()["revision"] == 1
        assert stored["kerning"] == {"To": -100, "aj": 35, "Zq": 30}
        assert client.get(project).json()["font_settings"] == stored
        assert client.patch(settings_url, json={"revision": 0, "settings": settings}).status_code == 409
        assert compile_revision(1)["kerning"] == expected
        for extension in ("ttf", "woff2"):
            data = client.get(project + f"/assets/{extension}?revision=1").content
            with TTFont(BytesIO(data)) as font:
                assert pairs(font) == expected

        override = {**stored, "t_kerning": -60, "kerning": {**stored["kerning"], "To": 0}}
        assert client.patch(settings_url, json={"revision": 1, "settings": override}).json() == {
            "revision": 2, "font_settings": override,
        }
        adjusted = compile_revision(2)
        assert adjusted["kerning_bundle"]["To"] == -60
        assert "To" not in adjusted["kerning"]
        assert adjusted["kerning"]["aj"] == 35
        reset = {**override, "kerning": {"aj": 35, "Zq": 30}}
        assert client.patch(settings_url, json={"revision": 2, "settings": reset}).json()["revision"] == 3
        assert compile_revision(3)["kerning"]["To"] == -60
        with TTFont(BytesIO(client.get(project + "/assets/ttf?revision=1").content)) as old:
            assert pairs(old)["To"] == -100


def test_full_character_sample_applies_p_bundle_and_keeps_straight_q_neutral(tmp_path):
    store = Store(tmp_path)
    with TestClient(create_app(store)) as client:
        footers = "capitals,digits_punctuation"
        image = client.get("/v1/sample", params={"footers": footers}).content
        upload = client.post("/v1/projects", data={"footers": footers},
                             files={"image": ("generated-sample.png", image, "image/png")}).json()
        assert run_next(store)
        project = "/v1/projects/" + upload["project_id"]
        draft = client.post(project + "/settings/preview", json={"revision": 0, "settings": {}})
        assert draft.status_code == 200
        defaults = json.loads(draft.headers["X-Yoinkfont-Kerning-Bundles"])
        assert -80 <= defaults["P"]["Po"] < 0
        assert defaults["P"]["P."] == -80
        assert defaults["q"]["qu"] == 0
        assert defaults["I"]["Io"] == 0
        assert "Pb" not in defaults["P"]

        settings = {"kerning_bundles": {**DEFAULT_KERNING_BUNDLES, "P": -40}, "kerning": {"Po": 0}}
        saved = client.patch(project + "/settings", json={"revision": 0, "settings": settings})
        assert saved.json()["font_settings"] == {**settings, "t_kerning": -80}
        queued = client.post(project + "/compile?revision=1").json()
        assert run_next(store)
        report = client.get(queued["status_url"]).json()["result"]
        assert all(report["characters"][character] == "extracted" for character in ascii_letters + digits)
        assert report["kerning_bundles"]["P"]["Po"] == report["kerning"]["Pa"] == -40
        assert "Po" not in report["kerning"]
        assert report["kerning"]["To"] == -80


def test_opt_in_capital_alignment_matches_preview_and_respects_manual_scale(tmp_path):
    store = Store(tmp_path)
    with TestClient(create_app(store)) as client:
        image = client.get("/v1/sample").content
        upload = client.post("/v1/projects", files={"image": ("page.png", image, "image/png")}).json()
        assert run_next(store)
        project = "/v1/projects/" + upload["project_id"]

        def preview(revision, settings):
            result = client.post(project + "/settings/preview", json={"revision": revision, "settings": settings})
            assert result.status_code == 200, result.text
            return result

        def geometry(font, character):
            name = font.getBestCmap()[ord(character)]
            glyph = font["glyf"][name]
            return list(glyph.getCoordinates(font["glyf"])[0]), font["hmtx"][name], glyph.yMax

        default = preview(0, {})
        assert json.loads(default.headers["X-Yoinkfont-Cap-Alignment"])["guide"] is None
        estimated = preview(0, {"align_capitals": True})
        assert 400 <= json.loads(estimated.headers["X-Yoinkfont-Cap-Alignment"])["guide"] <= 1600
        assert client.get(project).json()["revision"] == 0

        settings = {"align_capitals": True, "cap_height_units": 760}
        before_manual = preview(0, settings)
        with TTFont(BytesIO(default.content)) as untouched, TTFont(BytesIO(before_manual.content)) as aligned:
            assert geometry(aligned, "l") == geometry(untouched, "l")
            assert geometry(aligned, "L")[1] == geometry(untouched, "L")[1]
            assert geometry(aligned, "L")[2] == 760
            assert geometry(untouched, "L")[2] != 760
            assert geometry(aligned, "C")[2] > 760
            assert aligned["OS/2"].sCapHeight == 760

        slots = client.get(project + "/glyphs").json()["glyphs"]
        letter = next(slot for slot in slots if slot["character"] == "L")
        metrics_url = project + "/glyphs/76/metrics"
        request = {"revision": 0, "candidate_id": letter["selected"], "metrics": {"scale_percent": 120}}
        assert client.patch(metrics_url, json=request).json()["revision"] == 1
        draft = preview(1, settings)
        manual = preview(1, {})
        assert json.loads(draft.headers["X-Yoinkfont-Cap-Alignment"])["manual"] == ["L"]
        with TTFont(BytesIO(draft.content)) as aligned, TTFont(BytesIO(manual.content)) as untouched:
            assert geometry(aligned, "L") == geometry(untouched, "L")

        assert client.patch(project + "/settings", json={"revision": 1, "settings": settings}).json()["revision"] == 2
        rendered = client.post(metrics_url + "/preview", json={**request, "revision": 2, "metrics": {}})
        assert rendered.json()["draft"]["bounds"][3] == 760
        queued = client.post(project + "/compile?revision=2").json()
        assert run_next(store)
        assert client.get(queued["status_url"]).json()["result"]["cap_alignment"]["guide"] == 760
        for extension in ("ttf", "woff2"):
            data = client.get(project + f"/assets/{extension}?revision=2").content
            with TTFont(BytesIO(data)) as font, TTFont(BytesIO(draft.content)) as expected:
                assert font["OS/2"].sCapHeight == expected["OS/2"].sCapHeight == 760
                for character in "LTCl":
                    assert geometry(font, character) == geometry(expected, character)


def test_contextual_suggestion_is_shape_checked_and_requires_approval(tmp_path):
    store = Store(tmp_path)
    with TestClient(create_app(store)) as client:
        photo = alternate_x_fixture()
        uploaded = client.post("/v1/projects", files={"image": ("photo.png", photo, "image/png")}).json()
        assert run_next(store)
        base = "/v1/projects/" + uploaded["project_id"]
        slot = next(slot for slot in client.get(base + "/glyphs").json()["glyphs"] if slot["character"] == "x")
        crop, = slot["alternates"]
        metrics = client.patch(base + f"/glyphs/{ord('x')}/metrics", json={
            "revision": 0, "candidate_id": crop, "metrics": {"left_spacing": -55},
        })
        assert metrics.status_code == 200

        def preview(settings, pair):
            response = client.post(base + "/settings/preview", json={
                "revision": 1, "settings": settings, "suggest_for": pair,
            })
            assert response.status_code == 200
            return response, json.loads(response.headers["X-Yoinkfont-Contextual-Suggestion"])

        plain, suggestion = preview({}, "ox")
        assert suggestion == {"pair": "ox", "candidate": crop, "reason": "gap"}
        with TTFont(BytesIO(plain.content)) as font:
            assert "GSUB" not in font
        assert "contextual_alternates" not in client.get(base).json()["font_settings"]
        assert preview({}, "Tx")[1] is None
        assert preview({"kerning": {"ox": -160}}, "ox")[1] is None

        settings = {"contextual_alternates": {"ox": crop}}
        applied, suggestion = preview(settings, "ox")
        assert suggestion is None
        assert json.loads(applied.headers["X-Yoinkfont-Contextual-Alternates"]) == {"ox": crop}
        saved = client.patch(base + "/settings", json={"revision": 1, "settings": settings}).json()
        assert saved["revision"] == 2
        queued = client.post(base + "/compile?revision=2").json()
        assert run_next(store)
        assert client.get(queued["status_url"]).json()["result"]["contextual_alternates"] == {"ox": crop}
        for ext in ("ttf", "woff2"):
            with TTFont(BytesIO(client.get(base + "/assets/" + ext).content)) as font:
                assert [record.FeatureTag for record in font["GSUB"].table.FeatureList.FeatureRecord] == ["calt"]


def test_reviewed_join_exports_a_reversible_ligature(tmp_path):
    store = Store(tmp_path)
    with TestClient(create_app(store)) as client:
        photo, _ = quick_join_fixture(detached_dot=True)
        uploaded = client.post("/v1/projects", files={"image": ("photo.png", photo, "image/png")}).json()
        assert run_next(store)
        base = "/v1/projects/" + uploaded["project_id"]
        review = client.get(base + "/glyphs").json()
        word = next(word for word in review["words"] if word["text"] == "quick")
        crop = review["joined_crops"][str(word["id"])]
        assert crop["pair"] == "ck"
        assert word["box"][0] < crop["box"][0] < word["proposed_cut"]["x"] < crop["box"][2]

        settings_url = base + "/settings"
        approved = {"ligatures": {"ck": word["id"]}}
        wrong_pair = {"ligatures": {"ic": word["id"]}}
        assert client.patch(settings_url, json={"revision": 0, "settings": wrong_pair}).status_code == 422
        saved = client.patch(settings_url, json={"revision": 0, "settings": approved}).json()
        assert saved["revision"] == 1
        assert client.get(base).json()["font_settings"]["ligatures"] == approved["ligatures"]
        assert client.patch(settings_url, json={"revision": 0, "settings": {}}).status_code == 409
        draft = client.post(settings_url + "/preview", json={"revision": 1, "settings": approved})
        assert draft.status_code == 200
        queued = client.post(base + "/compile?revision=1").json()
        assert run_next(store)
        assert client.get(queued["status_url"]).json()["result"]["ligatures"] == approved["ligatures"]
        exports = [client.get(base + "/assets/" + ext).content for ext in ("ttf", "woff2")]
        outlines = []
        for data in [draft.content, *exports]:
            with TTFont(BytesIO(data)) as font:
                cmap = font.getBestCmap()
                first, second = (cmap[ord(char)] for char in "ck")
                gsub = font["GSUB"].table
                feature = next(record.Feature for record in gsub.FeatureList.FeatureRecord if record.FeatureTag == "liga")
                lookup = gsub.LookupList.Lookup[feature.LookupListIndex[0]]
                record = lookup.SubTable[0].ligatures[first][0]
                assert lookup.LookupType == 4 and record.Component == [second]
                assert record.LigGlyph not in cmap.values()
                glyph = font["glyf"][record.LigGlyph]
                assert glyph.numberOfContours and glyph.yMin <= 10
                outlines.append(list(glyph.coordinates))
        assert outlines[0] == outlines[1] == outlines[2]

        assert client.patch(settings_url, json={"revision": 1, "settings": {}}).json()["revision"] == 2
        queued = client.post(base + "/compile?revision=2").json()
        assert run_next(store)
        assert client.get(queued["status_url"]).json()["result"]["ligatures"] == {}
        with TTFont(BytesIO(client.get(base + "/assets/ttf").content)) as font:
            assert "GSUB" not in font


def test_contextual_alternates_preview_export_and_keep_manual_pair_spacing(tmp_path):
    store = Store(tmp_path)
    with TestClient(create_app(store)) as client:
        image = client.get("/v1/sample").content
        upload = client.post("/v1/projects", files={"image": ("page.png", image, "image/png")}).json()
        assert run_next(store)
        base = "/v1/projects/" + upload["project_id"]
        slots = {slot["character"]: slot for slot in client.get(base + "/glyphs").json()["glyphs"]}
        alternate = next(crop["id"] for crop in slots["o"]["candidates"] if crop["id"] != slots["o"]["selected"])
        state = client.get(base).json()
        settings = {"contextual_alternates": {"To": alternate}, "kerning": {"To": -70}}
        url = base + "/settings"
        invalid = {"revision": 0, "settings": {"contextual_alternates": {"To": slots["o"]["selected"]}}}
        assert client.patch(url, json=invalid).status_code == 422
        assert client.post(url + "/preview", json=invalid).status_code == 422
        preview = client.post(url + "/preview", json={"revision": 0, "settings": settings})
        assert preview.status_code == 200, preview.text
        assert json.loads(preview.headers["X-Yoinkfont-Contextual-Alternates"]) == {"To": alternate}
        assert client.get(base).json() == state

        def layout(data):
            with TTFont(BytesIO(data)) as font:
                cmap = font.getBestCmap()
                assert cmap[ord("o")] == "uni006F"
                name = "uni006F.alt1"
                assert name not in cmap.values()
                assert font["GSUB"].table.FeatureList.FeatureRecord[0].FeatureTag == "calt"
                shifts = {}
                for lookup in font["GPOS"].table.LookupList.Lookup:
                    for subtable in lookup.SubTable:
                        if "uni0054" in subtable.Coverage.glyphs:
                            index = subtable.Coverage.glyphs.index("uni0054")
                            shifts.update({record.SecondGlyph: record.Value1.XAdvance
                                           for record in subtable.PairSet[index].PairValueRecord})
                assert shifts["uni006F"] == shifts[name] == -70
                glyph = font["glyf"][name]
                return list(glyph.getCoordinates(font["glyf"])[0]), font["hmtx"][name]

        draft_layout = layout(preview.content)
        saved = client.patch(url, json={"revision": 0, "settings": settings})
        assert saved.json()["revision"] == 1
        assert client.get(base).json()["font_settings"]["contextual_alternates"] == {"To": alternate}
        queued = client.post(base + "/compile?revision=1").json()
        assert run_next(store)
        assert client.get(queued["status_url"]).json()["result"]["contextual_alternates"] == {"To": alternate}
        for extension in ("ttf", "woff2"):
            assert layout(client.get(base + f"/assets/{extension}?revision=1").content) == draft_layout

        excluded = client.delete(base + f"/glyphs/111/alternates/{alternate}?revision=1")
        assert excluded.json()["revision"] == 2
        queued = client.post(base + "/compile?revision=2").json()
        assert run_next(store)
        report = client.get(queued["status_url"]).json()["result"]
        assert report["contextual_alternates"] == {}
        assert report["inactive_contextual_alternates"] == ["To"]
        assert report["kerning"]["To"] == -70
        with TTFont(BytesIO(client.get(base + "/assets/ttf?revision=2").content)) as font:
            assert "GSUB" not in font
        assert client.get(base).json()["font_settings"]["contextual_alternates"] == {"To": alternate}
