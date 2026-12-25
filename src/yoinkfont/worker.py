import logging
from time import sleep, time

from . import __version__
from .compiler import compile_automatic_woff2, compile_font, reference_extraction
from .diagnostics import run_diagnostic
from .fixture import sample_page
from .preprocess import prepare_page
from .prompts import PROMPT_ID, expected_text
from .recovery import extract_photo
from .store import Store


def run_next(store: Store) -> bool:
    job = store.claim()
    if job is None:
        return False
    project = store.project(job["project"])
    try:
        if not project or project["deleted_source"] or project["expires"] <= time():
            raise ValueError("The source photo has expired or was removed.")
        if job["kind"] == "extract":
            payload = store.asset(job["project"], "upload")
            if payload is None:
                raise ValueError("The source photo is no longer available.")
            assets, result = prepare_page(payload)
            result["engine_version"] = __version__
            result["prompt_id"] = PROMPT_ID
            result["extraction"] = extract_photo(assets, result, expected_text(project["footers"]))
        elif job["kind"] == "diagnostic":
            assets, result = run_diagnostic(store, job, project)
        else:
            mask = store.asset(job["project"], "mask")
            if mask is None:
                raise ValueError("The ink mask is no longer available.")
            extraction = store.glyphs(job["project"])
            if extraction is None or extraction["revision"] != job["revision"]:
                raise ValueError("Compilation was superseded by a newer edit.")
            family = f"Yoinkfont {job['project'][:12]}"
            assets, result = compile_font(mask, extraction, family, settings=project["font_settings"])
            result["revision"] = job["revision"]
            if job["revision"] and not store.automatic_woff2(job["project"]):
                automatic = store.automatic_extraction(job["project"])
                if automatic is not None:
                    try:
                        assets["automatic"] = compile_automatic_woff2(mask, automatic, family)
                    except ValueError:
                        # A repaired project can have usable glyphs where the automatic run had none.
                        pass
            if project["sample"]:
                _, annotations = sample_page(project["footers"], fixture=project["sample_fixture"] or "print")
                reference, report = compile_font(mask, reference_extraction(annotations),
                                                 f"{family} Reference")
                assets["reference"] = reference["woff2"]
                result["reference"] = report
        store.finish(job, assets, result)
    except ValueError as exc:
        store.finish(job, {}, error=str(exc))
    except Exception:
        logging.exception("Yoinkfont job %s failed", job["id"])
        store.finish(job, {}, error="Processing failed. Check the local worker log for this job.")
    return True


def main():
    store = Store.local()
    store.recover()
    next_cleanup = 0
    while True:
        if time() >= next_cleanup:
            store.purge_expired()
            next_cleanup = time() + 60
        if not run_next(store):
            sleep(0.25)


if __name__ == "__main__":
    main()
