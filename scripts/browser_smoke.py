"""Exercise the generated-sample review and export workflow in a real browser."""

import argparse
from contextlib import ExitStack
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from docker_smoke import FONT_HEADERS, fetch, wait_for_api


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def exercise(page, base_url):
    page.goto(base_url)
    page.get_by_role("button", name="Try generated sample").click()
    expect(page.locator("#coverage")).to_have_text("34 of 34 character slots have candidates.")
    project = parse_qs(urlsplit(page.url).query)["project"][0]
    project_path = f"/v1/projects/{project}"

    page.locator("#letter-list").get_by_role("button", name="a", exact=True).click()
    expect(page.get_by_role("img", name="Magnified ink crop")).to_be_visible()
    page.get_by_role("button", name="Adjust metrics").click()
    page.get_by_label("Baseline shift").fill("40")
    with page.expect_response(re.compile(r"/glyphs/97/metrics$")) as saved:
        page.get_by_role("button", name="Save metrics").click()
    assert saved.value.ok and saved.value.json()["revision"] == 1

    page.reload()
    expect(page.locator("#coverage")).to_have_text("34 of 34 character slots have candidates.")
    page.locator("#letter-list").get_by_role("button", name="a", exact=True).click()
    page.get_by_role("button", name="Adjust metrics").click()
    expect(page.get_by_label("Baseline shift")).to_have_value("40")
    page.get_by_role("button", name="Cancel", exact=True).click()
    page.get_by_role("link", name="Open specimen").click()
    page.get_by_role("button", name="Compile font").click()
    expect(page.locator("#font-status")).to_contain_text("Revision 1", timeout=30_000)
    page.get_by_label("Try new text").fill("Today I felt warm.")
    expect(page.locator("#render")).to_have_text("Today I felt warm.")
    assert page.evaluate(
        "(family) => [...document.fonts].some(face => face.family === family && face.status === 'loaded')",
        f"Yoinkfont-{project}-1",
    )

    for extension, signature in FONT_HEADERS.items():
        asset = f"{project_path}/assets/{extension}?revision=1"
        link = page.locator(f'#downloads a[download$=".{extension}"]')
        expect(link).to_have_attribute("href", asset)
        with page.expect_download() as event:
            link.click()
        content = Path(event.value.path()).read_bytes()
        assert content.startswith(signature) and content == fetch(base_url, asset)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--channel", help="Use an installed Chromium channel such as msedge.")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="yoinkfont-browser-") as data, ExitStack() as stack:
        env = dict(os.environ, YOINKFONT_DATA=data)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        base_url = f"http://127.0.0.1:{port}"
        api = subprocess.Popen([sys.executable, "-m", "uvicorn", "yoinkfont.api:app", "--factory",
                                "--host", "127.0.0.1", "--port", str(port)], env=env)
        stack.callback(stop, api)
        wait_for_api(base_url)
        worker = subprocess.Popen([sys.executable, "-m", "yoinkfont.worker"], env=env)
        stack.callback(stop, worker)
        playwright = stack.enter_context(sync_playwright())
        browser = playwright.chromium.launch(channel=args.channel)
        stack.callback(browser.close)
        exercise(browser.new_page(), base_url)
    print("Browser smoke passed: saved glyph edit, revision 1 preview, and both downloads.")


if __name__ == "__main__":
    main()
