from collections import Counter
from importlib.metadata import version

from . import __version__
from .compiler import compile_font
from .extract import extract_page
from .kerning import DEFAULT_KERNING_BUNDLES, DEFAULT_T_KERNING
from .preprocess import MIN_LOCAL_CONTRAST, remask_page
from .prompts import PROMPT_ID, expected_text


def baseline_contrast(extraction):
    return extraction.get("preprocessing_parameters", {}).get("min_local_contrast", MIN_LOCAL_CONTRAST)


def diagnostic_summary(page, extraction, timings, font):
    coverage = {slot["character"]: len(slot["candidates"]) for slot in extraction["glyphs"]}
    return {
        "engine_version": page.get("engine_version"),
        "preprocessing_parameters": page.get("preprocessing_parameters", {}),
        "matching_parameters": extraction.get("matching_parameters", {}),
        "page_size_px": [page["width"], page["height"]],
        "ink_fraction": page["ink_fraction"],
        "timings_ms": {**timings, "match": extraction["elapsed_ms"]},
        "word_regions_by_status": dict(Counter(word["status"] for word in extraction["words"])),
        "glyph_candidate_counts": coverage,
        "selected_glyphs": sum(bool(slot["selected"]) for slot in extraction["glyphs"]),
        "warnings": extraction["warnings"],
        "specimen_font": font,
    }


def diagnostic_font(mask, extraction, family, settings):
    try:
        assets, report = compile_font(mask, extraction, family, settings=settings, formats=("woff2",))
    except ValueError as exc:
        return None, {"available": False, "reason": str(exc)}
    return assets["woff2"], {
        "available": True, "line_height_units": report["line_height_units"],
        "compile_ms": report["elapsed_ms"], "woff2_bytes": report["sizes"]["woff2"],
    }


def run_diagnostic(store, job, project):
    project_id = job["project"]
    baseline = store.extraction_result(project_id)
    normalized = store.asset(project_id, "normalized")
    original_mask = store.asset(project_id, "mask")
    if baseline is None or normalized is None or original_mask is None:
        raise ValueError("The original extraction and its images are required for a rerun.")

    mask, rerun = remask_page(normalized, job["min_local_contrast"], baseline.get("preprocessing_parameters", {}))
    extraction = extract_page(mask, expected_text(project["footers"]))
    if baseline.get("preprocessing_parameters", {}).get("blue_ink_recovery"):
        extraction["warnings"].insert(0, "This contrast rerun uses grayscale. The original used blue-ink recovery.")
    font_settings = {"t_kerning": DEFAULT_T_KERNING, "kerning_bundles": DEFAULT_KERNING_BUNDLES}
    before_font, before_metrics = diagnostic_font(original_mask, baseline["extraction"], "Original extraction", font_settings)
    after_font, after_metrics = diagnostic_font(mask, extraction, "Diagnostic rerun", font_settings)
    rerun_page = {**baseline, **rerun, "engine_version": __version__}
    report = {
        "schema_version": 1,
        "prompt_id": baseline.get("prompt_id", PROMPT_ID),
        "prompt_footers": project["footers"],
        "fixture_id": f"generated-{project['sample_fixture'] or 'print'}:{PROMPT_ID}" if project["sample"] else None,
        "review_revision_at_start": job["revision"],
        "setting": {"name": "min_local_contrast", "original": baseline_contrast(baseline),
                    "original_recorded": "min_local_contrast" in baseline.get("preprocessing_parameters", {}),
                    "rerun": job["min_local_contrast"]},
        "rerun_libraries": {package: version(package) for package in ("Pillow", "numpy", "fonttools", "vtracer")},
        "specimen_font_settings": font_settings,
        "original": diagnostic_summary(baseline, baseline["extraction"], baseline["timings_ms"], before_metrics),
        "rerun": diagnostic_summary(rerun_page, extraction,
                                    {**rerun["timings_ms"], "queue": round((job["started"] - job["queued"]) * 1000, 1)},
                                    after_metrics),
    }
    assets = {"mask": mask}
    if before_font:
        assets["original.woff2"] = before_font
    if after_font:
        assets["rerun.woff2"] = after_font
    return assets, {
        "report": report, "words": extraction["words"],
        "glyph_selections": {slot["character"]: slot["selected"] for slot in extraction["glyphs"]},
    }
