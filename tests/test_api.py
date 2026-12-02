from fastapi.testclient import TestClient

from yoinkfont.api import create_app
from yoinkfont.store import Store
from yoinkfont.worker import run_next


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
