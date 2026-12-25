"""Run Yoinkfont's extraction and compiler against a pilot scorecard."""

import argparse
import csv
import json
from pathlib import Path
from time import perf_counter

from yoinkfont import __version__
from yoinkfont.compiler import compile_font
from yoinkfont.fixture import sample_page
from yoinkfont.kerning import DEFAULT_KERNING_BUNDLES, DEFAULT_T_KERNING
from yoinkfont.preprocess import MAX_BYTES, prepare_page
from yoinkfont.prompts import PROMPT_ID, expected_text
from yoinkfont.recovery import extract_photo


def scorecard_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not {"photo_id", "photo_path"} <= set(reader.fieldnames or []):
            raise ValueError("The scorecard needs photo_id and photo_path columns.")
        rows = list(reader)
    ids = [row["photo_id"].strip() for row in rows]
    if any(not value for value in ids) or len(ids) != len(set(ids)):
        raise ValueError("Every photo needs a unique, nonempty photo_id.")
    return rows


def measure(row, scorecard_dir):
    result = {key: (row.get(key) or "").strip()
              for key in ("photo_id", "writer_id", "split", "style")}
    result.update(outcome="input_error", warnings=[])
    stage = "input"
    try:
        if (row.get("prompt_id") or PROMPT_ID).strip() != PROMPT_ID:
            raise ValueError("Unsupported prompt ID.")
        footers = (row.get("footers") or "").split()
        text = expected_text(footers)
        result["footers"] = footers
        source = row["photo_path"].strip()
        if source == "@generated":
            photo, _ = sample_page(footers)
        elif source:
            with (scorecard_dir / source).open("rb") as stream:
                photo = stream.read(MAX_BYTES + 1)
            if len(photo) > MAX_BYTES:
                raise ValueError("Photo exceeds the 12 MiB upload limit.")
        else:
            raise ValueError("Missing photo_path.")

        timings = result["timings_ms"] = {}
        stage = "preprocess"
        started = perf_counter()
        images, metadata = prepare_page(photo)
        timings[stage] = round((perf_counter() - started) * 1000, 1)
        stage = "extract"
        extraction = extract_photo(images, metadata, text)
        timings[stage] = extraction["elapsed_ms"]
        result.update(
            detected_lines=len(extraction["lines"]),
            detected_regions=len(extraction["words"]),
            selected_slots=sum(bool(slot["selected"]) for slot in extraction["glyphs"]),
            requested_slots=len(extraction["glyphs"]),
            warnings=extraction["warnings"],
        )
        if not result["selected_slots"]:
            result["outcome"] = "no_usable_glyphs"
            return result

        stage = "compile"
        _, report = compile_font(images["mask"], extraction, settings={
            "t_kerning": DEFAULT_T_KERNING,
            "kerning_bundles": DEFAULT_KERNING_BUNDLES,
        })
        timings[stage] = report["elapsed_ms"]
        result.update(outcome="compiled", font_sizes_bytes=report["sizes"])
    except (OSError, ValueError) as error:
        result.update(outcome=f"{stage}_error",
                      error=error.strerror if isinstance(error, OSError) else str(error))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scorecard", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.resolve() == args.scorecard.resolve():
        parser.error("Choose an output path separate from the scorecard.")
    try:
        rows = scorecard_rows(args.scorecard)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    if not rows:
        parser.error("The scorecard contains no photo rows.")

    results = [measure(row, args.scorecard.parent) for row in rows]
    report = {"engine_version": __version__, "prompt_id": PROMPT_ID, "photos": results}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    for photo in results:
        print(f"{photo['photo_id']}: {photo['outcome']}")
    print(f"Wrote {len(results)} results to {args.out}")
    return int(any(photo["outcome"].endswith("_error") for photo in results))


if __name__ == "__main__":
    raise SystemExit(main())
