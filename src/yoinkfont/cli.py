import argparse
import json
from pathlib import Path
from typing import get_args

from . import __version__
from .compiler import compile_font
from .extract import extract_page
from .fixture import SampleFixture, sample_page
from .kerning import DEFAULT_KERNING_BUNDLES, DEFAULT_T_KERNING
from .preprocess import MAX_BYTES, MIN_LOCAL_CONTRAST, prepare_page, remask_page
from .prompts import FOOTERS, PROMPT_ID, expected_text
from .recovery import extract_photo


def main():
    parser = argparse.ArgumentParser(description="Compile a font from the Yoinkfont prompt.")
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--image", type=Path)
    inputs.add_argument("--sample", nargs="?", const="print", choices=get_args(SampleFixture))
    parser.add_argument("--footer", choices=FOOTERS, action="append", default=[])
    parser.add_argument("--t-kerning", type=int, default=DEFAULT_T_KERNING,
                        help="Kerning bundle after T in font units. Use 0 to turn it off (default: %(default)s).")
    parser.add_argument("--min-local-contrast", type=int, default=MIN_LOCAL_CONTRAST,
                        help="Minimum local ink contrast (1–64, default: %(default)s).")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if not -200 <= args.t_kerning <= 200:
        parser.error("--t-kerning must be between -200 and 200")
    if not 1 <= args.min_local_contrast <= 64:
        parser.error("--min-local-contrast must be between 1 and 64")
    try:
        if args.image:
            with args.image.open("rb") as source:
                photo = source.read(MAX_BYTES + 1)
            if len(photo) > MAX_BYTES:
                raise ValueError("Use a JPEG, PNG, or WebP image under 12 MiB.")
        else:
            photo, _ = sample_page(args.footer, fixture=args.sample)
        images, metadata = prepare_page(photo)
        mask = images["mask"]
        if args.min_local_contrast != MIN_LOCAL_CONTRAST:
            mask, remasked = remask_page(images["normalized"], args.min_local_contrast,
                                          metadata["preprocessing_parameters"])
            metadata.update(remasked)
        metadata.update(engine_version=__version__, prompt_id=PROMPT_ID)
        if args.sample:
            metadata["fixture_id"] = f"generated-{args.sample}:{PROMPT_ID}"
        text = expected_text(args.footer)
        if args.min_local_contrast == MIN_LOCAL_CONTRAST:
            extraction = extract_photo(images, metadata, text)
            mask = images["mask"]
        else:
            extraction = extract_page(mask, text)
        assets, report = compile_font(
            mask, extraction,
            settings={"t_kerning": args.t_kerning, "kerning_bundles": DEFAULT_KERNING_BUNDLES},
        )
        args.out.mkdir(parents=True, exist_ok=True)
        for extension, data in assets.items():
            (args.out / f"yoinkfont.{extension}").write_bytes(data)
        (args.out / "report.json").write_text(json.dumps(
            {"page": metadata, "extraction": extraction, "font": report}, indent=2), encoding="utf-8")
        print(f"Wrote TTF, WOFF2, and report to {args.out}")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
