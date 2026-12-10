"""Build and exercise a disposable Yoinkfont Compose stack with the generated sample."""

import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from time import monotonic, sleep
from urllib.error import URLError
from urllib.request import Request, urlopen
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
STARTUP_TIMEOUT = 60
JOB_TIMEOUT = 120
FONT_HEADERS = {"ttf": b"\0\1\0\0", "woff2": b"wOF2"}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def fetch(base_url, path, *, data=None, headers=None):
    request = Request(base_url + path, data=data, headers=headers or {})
    with urlopen(request, timeout=5) as response:
        return response.read()


def wait_for_api(base_url):
    deadline = monotonic() + STARTUP_TIMEOUT
    while True:
        try:
            fetch(base_url, "/v1/prompts")
            return
        except (URLError, TimeoutError) as error:
            if monotonic() >= deadline:
                raise RuntimeError(f"API did not become ready at {base_url}: {error}") from error
            sleep(0.5)


def wait_for_job(base_url, queued, name):
    deadline = monotonic() + JOB_TIMEOUT
    while True:
        job = json.loads(fetch(base_url, queued["status_url"]))
        if job["status"] == "succeeded":
            return job["result"]
        if job["status"] == "failed":
            raise RuntimeError(f"{name} failed: {job.get('error')}")
        if monotonic() >= deadline:
            raise RuntimeError(f"{name} timed out in state {job['status']}.")
        sleep(0.5)


def download_fonts(base_url, project_path):
    fonts = {}
    for extension, header in FONT_HEADERS.items():
        content = fetch(base_url, f"{project_path}/assets/{extension}?revision=0")
        require(len(content) > 4 and content.startswith(header), f"Invalid {extension} download.")
        fonts[extension] = content
    return fonts


def exercise_sample(base_url):
    require(b"Handwriting testbed" in fetch(base_url, "/"), "Testbed HTML is missing.")
    for asset in ("style.css", "app.js", "workspace-tabs.bundle.js", "ibm-plex-sans-latin.woff2"):
        require(fetch(base_url, f"/static/{asset}"), f"Empty testbed asset: {asset}")

    sample = fetch(base_url, "/v1/sample")
    require(sample.startswith(b"\x89PNG\r\n\x1a\n"), "Generated sample is not a PNG.")
    boundary = uuid4().hex
    upload = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="image"; filename="generated-sample.png"\r\n'
        "Content-Type: image/png\r\n\r\n"
    ).encode("ascii") + sample + f"\r\n--{boundary}--\r\n".encode("ascii")
    queued = json.loads(fetch(base_url, "/v1/projects", data=upload, headers={
        "Content-Type": f"multipart/form-data; boundary={boundary}",
    }))
    extraction = wait_for_job(base_url, queued, "Extraction")["extraction"]
    glyphs = extraction["glyphs"]
    require(len(glyphs) == 34 and all(slot["selected"] for slot in glyphs),
            "Expected all 34 generated-sample slots to have selected glyphs.")

    project_path = f"/v1/projects/{queued['project_id']}"
    compile_job = json.loads(fetch(base_url, project_path + "/compile?revision=0", data=b""))
    result = wait_for_job(base_url, compile_job, "Compilation")
    require(result["revision"] == 0 and result["reference"]["sizes"]["woff2"] > 0,
            "Expected revision 0 and a generated reference font.")
    return project_path, compile_job["job_id"], download_fonts(base_url, project_path)


def verify_persistence(base_url, project_path, compile_id, fonts):
    project = json.loads(fetch(base_url, project_path))
    require(project["last_compiled"] == {"id": compile_id, "revision": 0},
            "Compiled revision metadata was lost when the stack was recreated.")
    require(download_fonts(base_url, project_path) == fonts,
            "A font download changed when the stack was recreated.")


def smoke_test():
    docker = shutil.which("docker")
    require(docker, "Docker CLI was not found. Install Docker with Compose v2 and start the engine.")
    subprocess.run([docker, "compose", "version"], check=True)
    subprocess.run([docker, "info", "--format", "{{.ServerVersion}}"], check=True)

    project = f"yoinkfont-smoke-{uuid4().hex[:12]}"
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    base_url = f"http://127.0.0.1:{port}"
    env = dict(os.environ, YOINKFONT_PORT=str(port), YOINKFONT_IMAGE=f"yoinkfont-smoke:{project}")
    command = [docker, "compose", "--file", str(ROOT / "compose.yaml"), "--project-name", project]

    def compose(*args, check=True):
        return subprocess.run([*command, *args], cwd=ROOT, env=env, check=check)

    try:
        compose("up", "-d", "--build")
        wait_for_api(base_url)
        project_path, compile_id, fonts = exercise_sample(base_url)
        print("Generated sample extracted 34 glyphs and exported TTF and WOFF2.", flush=True)
        compose("down")
        compose("up", "-d", "--no-build")
        wait_for_api(base_url)
        verify_persistence(base_url, project_path, compile_id, fonts)
    except Exception:
        compose("logs", "--tail", "60", "api", "worker", check=False)
        raise
    finally:
        cleanup = compose("down", "--volumes", "--remove-orphans", "--rmi", "all", check=False)
        if cleanup.returncode:
            print(f"Cleanup failed for Compose project {project}.", file=sys.stderr)
    require(cleanup.returncode == 0, "The smoke stack could not be fully removed.")
    print("Docker smoke test passed. Project data and both fonts survived container recreation.")


if __name__ == "__main__":
    try:
        smoke_test()
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f"Docker smoke test failed: {error}")
