from io import BytesIO

import numpy as np
from PIL import Image

from .extract import rests_on_baseline, runs
from .strokes import group_detached_strokes


def joined_crops(mask_png, extraction, choices=None):
    """Recover intact pair crops from detected joins, including older extractions."""
    words = [word for word in extraction.get("words", ()) if word.get("proposed_cut")
             and (choices is None or word["id"] in choices.values())]
    if not words:
        return {}
    with Image.open(BytesIO(mask_png)) as image:
        crops = {}
        for word in words:
            left, top, right, bottom = word["box"]
            strip = np.asarray(image.crop(word["box"]).convert("L")) < 128
            cut = word["proposed_cut"]
            offset = cut["after_index"]
            token = word["text"]
            pair = token[offset:offset + 2]
            if len(pair) != 2 or not pair.isascii() or not pair.isalpha():
                continue
            x = cut["x"] - left
            spans = runs(strip.any(axis=0))
            split = []
            for start, end in spans:
                split.extend(((start, x), (x, end)) if start < x < end else ((start, end),))
            if len(split) != len(token):
                split = group_detached_strokes(strip, split, token)
            if (not split or len(split) != len(token) or
                    split[offset][1] != x or split[offset + 1][0] != x):
                continue
            start, end = split[offset][0], split[offset + 1][1]
            ink_rows = np.flatnonzero(strip[:, start:end].any(axis=1))
            ink_bottom = top + int(ink_rows[-1]) + 1
            anchors = [top + int(np.flatnonzero(strip[:, a:b].any(axis=1))[-1]) + 1
                       for char, (a, b) in zip(pair, split[offset:offset + 2])
                       if rests_on_baseline(char)]
            baseline = max(anchors) if anchors else next(
                (line["baseline"] for line in extraction["lines"] if line["box"][1] == top), ink_bottom)
            crops[word["id"]] = {"pair": pair, "box": [left + start, top + int(ink_rows[0]), left + end, ink_bottom],
                                 "baseline": baseline}
        return crops
