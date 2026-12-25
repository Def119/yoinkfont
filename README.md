# Yoinkfont

Yoinkfont extracts letter candidates from a photo of a known handwriting prompt and compiles them into TTF and WOFF2. The local testbed shows the same processing jobs and fonts that API clients receive.

## Develop locally with Python

Use Python 3.11 or newer. From the repository root in PowerShell, create a virtual environment and install the project in editable mode once.

~~~powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[test]"
~~~

Run the worker in one terminal and the HTTP API in another. Start both from the repository root so they share the same data directory.

~~~powershell
.\.venv\Scripts\python.exe -m yoinkfont.worker
~~~

~~~powershell
.\.venv\Scripts\python.exe -m uvicorn yoinkfont.api:app --factory --host 127.0.0.1 --port 8000 --reload --reload-dir src
~~~

On macOS and Linux, use `.venv/bin/python` for the virtual environment commands. The API reloads when its Python source changes. Restart the worker after changing extraction or compilation code. The default data directory is `.yoinkfont/`. Set `YOINKFONT_DATA` to the same path in both terminals to use another directory. [Interactive API schema](http://localhost:8000/docs)

Run the tests or test the extraction engine directly from PowerShell.

~~~powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m yoinkfont.cli --sample --out .yoinkfont/exports
~~~

## Run with Docker Compose

From the repository root, start both processes with `docker compose up --build`. The named volume preserves projects across restarts. Stop the services with `docker compose down`.

With Docker running and Python 3 available, run `python scripts/docker_smoke.py` from the repository root. It builds an isolated Compose stack, checks that the testbed assets load, extracts all 34 glyph slots from the generated sample, compiles TTF and WOFF2, and verifies that both downloads are identical after recreating the containers. It removes the smoke containers, image, and volume when finished.

## Run the browser smoke test

With the project installed in your active Python environment, run these commands from the repository root.

~~~sh
python -m pip install playwright
python -m playwright install chromium
python scripts/browser_smoke.py
~~~

If Microsoft Edge is installed, you can skip the Chromium download and run `python scripts/browser_smoke.py --channel msedge`. The script starts a temporary API and worker on a free local port, uses the generated sample, and verifies a saved glyph correction, the reviewed preview, and both downloads.

## Try the testbed

Open [the testbed](http://localhost:8000/) and choose **Try generated sample**. When extraction finishes, open **Prompt matches and letters**, then select a word or letter to locate it on the source page and ink mask. Choose **Compile font**, type a new sentence, compare the automatic and reference fonts, and download TTF, WOFF2, CSS, or the coverage report. A personal photo goes through the same upload endpoint.

Refresh a project URL to resume viewing its results. Source images expire 24 hours after upload. Use **Delete project** to remove a run and its assets.

The testbed serves the bundled Ant Design tabs locally. When changing `frontend/workspace-tabs.jsx`, run `npm ci` and `npm run build:tabs` from the repository root to rebuild the browser bundle and its license notices.

## Prototype scope

The initial extractor handles clearly separated letters and known word order. Word matches are proposals derived from the prompt. It withholds assignments when the word count differs and withholds multi-letter words with ambiguous column splits. The generated print fixture verifies the workflow and font formats. Measuring handwriting yield requires real photos. Manual review edits and touching-letter recovery are upcoming phases.

The local setup is for a single user. For architecture details, see the sibling `yoinkfonts-docs` checkout. [Service architecture](../yoinkfonts-docs/SERVICE_ARCHITECTURE.md) · [Codebase architecture](../yoinkfonts-docs/CODEBASE_ARCHITECTURE.md)
