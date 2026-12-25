"""Recover prompt candidates from blue ink when the page border interfered."""

from io import BytesIO
from time import perf_counter

import numpy as np
from PIL import Image, ImageFilter

from .extract import extract_page, find_line_spans
from .preprocess import png


def extract_photo(assets: dict, metadata: dict, text: str) -> dict:
    extraction = extract_page(assets["mask"], text)
    if not metadata.get("page_edges_isolated") or any(
        slot["selected"] for slot in extraction["glyphs"]
    ):
        return extraction

    started = perf_counter()
    recovered = recover_blue_ink(assets, text)
    recovery_ms = (perf_counter() - started) * 1000
    if recovered is None:
        extraction["elapsed_ms"] = round(extraction["elapsed_ms"] + recovery_ms, 1)
        return extraction
    assets["mask"], result = recovered
    with Image.open(BytesIO(assets["mask"])) as mask:
        metadata["ink_fraction"] = round(float((np.asarray(mask) < 128).mean()), 4)
    metadata["preprocessing_parameters"]["blue_ink_recovery"] = True
    result["elapsed_ms"] = round(extraction["elapsed_ms"] + recovery_ms, 1)
    result["warnings"].insert(0, "Recovered blue-ink candidates. Review the word labels and crops before export.")
    return result


def recover_blue_ink(assets: dict, text: str) -> tuple[bytes, dict] | None:
    with Image.open(BytesIO(assets["original"])) as source:
        red, green, blue = np.asarray(source.convert("RGB"), dtype=np.int16).transpose(2, 0, 1)
    with Image.open(BytesIO(assets["mask"])) as source:
        gray_ink = np.asarray(source) < 128
    blue_excess = blue - np.maximum(red, green)
    pen = (red >= 40) & (red < 195)
    strict = (blue_excess >= 24) & pen
    line_spans = [(max(0, top - 5), min(len(strict), bottom + 5))
                  for top, bottom in find_line_spans(strict)]
    # Scale the stroke neighborhood to the resolution used for phone captures.
    radius = max(1, round(max(gray_ink.shape) / 1100))

    for threshold in (12, 22):
        seed = (blue_excess >= threshold) & pen
        if not seed.any():
            continue
        nearby = Image.fromarray(seed.astype(np.uint8) * 255).filter(ImageFilter.MaxFilter(4 * radius + 3))
        ink = gray_ink & (np.asarray(nearby) > 0)
        stroke_filter = 2 * radius + 1
        closed = Image.fromarray(ink.astype(np.uint8) * 255).filter(
            ImageFilter.MaxFilter(stroke_filter)).filter(ImageFilter.MinFilter(stroke_filter))
        mask = png(Image.fromarray(255 - np.asarray(closed)))
        if threshold == 12:
            candidate = extract_page(mask, text, line_spans=line_spans)
            minimum_proposed = .70
        else:
            candidate = extract_page(mask, text, word_gap_ratio=.24)
            wider = extract_page(mask, text, word_gap_ratio=.30)
            if ([word["text"] for word in candidate["words"]] != text.split()
                    or candidate["words"] != wider["words"]):
                continue
            minimum_proposed = .50
        if (sum(word["status"] == "proposed" for word in candidate["words"])
                >= minimum_proposed * len(text.split())
                and any(slot["selected"] for slot in candidate["glyphs"])):
            return mask, candidate
    return None
