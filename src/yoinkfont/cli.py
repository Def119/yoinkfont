import argparse
import json
from pathlib import Path

from .compiler import compile_font
from .extract import extract_page
from .fixture import sample_page
from .kerning import DEFAULT_KERNING_BUNDLES, DEFAULT_T_KERNING
from .preprocess import MAX_BYTES, prepare_page
from .prompts import FOOTERS, expected_text


def main():
    parser = argparse.ArgumentParser(description="Compile a font from the Yoinkfont prompt.")
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--image", type=Path)
    inputs.add_argument("--sample", action="store_true")
    parser.add_argument("--footer", choices=FOOTERS, action="append", default=[])
    parser.add_argument("--t-kerning", type=int, default=DEFAULT_T_KERNING,
                        help="Kerning bundle after T in font units. Use 0 to turn it off (default: %(default)s).")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if not -200 <= args.t_kerning <= 200:
        parser.error("--t-kerning must be between -200 and 200")
    try:
        if args.image:
            with args.image.open("rb") as source:
                photo = source.read(MAX_BYTES + 1)
            if len(photo) > MAX_BYTES:
                raise ValueError("Use a JPEG, PNG, or WebP image under 12 MiB.")
        else:
            photo, _ = sample_page(args.footer)
        images, metadata = prepare_page(photo)
        extraction = extract_page(images["mask"], expected_text(args.footer))
        assets, report = compile_font(
            images["mask"], extraction,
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
