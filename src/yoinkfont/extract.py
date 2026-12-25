from collections.abc import Iterator
from io import BytesIO
from time import perf_counter

import numpy as np
from PIL import Image

from .alignment import align_spans, find_extra_region, repair_word_boundaries
from .ranking import select_glyph_candidates
from .strokes import group_detached_strokes


MIN_WORD_GAP = 7
WORD_GAP_HEIGHT_RATIO = .47


def runs(occupied: np.ndarray) -> list[tuple[int, int]]:
    edges = np.flatnonzero(np.diff(np.pad(occupied.astype(np.int8), 1)))
    return list(zip(edges[::2].tolist(), edges[1::2].tolist()))


def merge_runs(spans: list[tuple[int, int]], gap: int) -> list[tuple[int, int]]:
    merged = []
    for start, end in spans:
        if merged and start - merged[-1][1] <= gap:
            merged[-1] = merged[-1][0], end
        else:
            merged.append((start, end))
    return merged


def find_line_spans(ink: np.ndarray) -> list[tuple[int, int]]:
    height, width = ink.shape
    # Keep border shadows out of the row projection. The subsequent glyph crops
    # still use the full-width mask.
    margin = round(width * 0.025)
    row_ink = ink[:, margin:width - margin].sum(axis=1)
    gap = min(22, max(9, round(height * 0.009)))
    minimum_height = max(4, round(height * 0.006))
    bands = merge_runs(runs(row_ink >= 3), gap)
    # Retain adjacent thin strokes without letting them join two lines.
    spans = []
    for index, (top, bottom) in enumerate(bands):
        if bottom - top < minimum_height:
            continue
        previous_end = bands[index - 1][1] if index else 0
        next_start = bands[index + 1][0] if index + 1 < len(bands) else height
        while top > max(previous_end, bands[index][0] - 4) and row_ink[top - 1]:
            top -= 1
        while bottom < min(next_start, bands[index][1] + 4) and row_ink[bottom]:
            bottom += 1
        spans.append((top, bottom))
    return spans


def find_character_spans(strip: np.ndarray) -> list[tuple[int, int]]:
    height, width = strip.shape
    support = strip.sum(axis=0)
    spans = []
    for left, right in runs(support >= 2):
        if support[left:right].sum() < max(3, round(height * .42)):
            continue
        near_edge = left < width * .024 or right > width * .985
        if near_edge and right - left < height * .24:
            continue
        spans.append((left, right))
    return merge_runs(spans, max(1, round(height * .035)))


def narrow_bridges(ink: np.ndarray) -> Iterator[tuple[int, int, int]]:
    rows = np.flatnonzero(ink.any(axis=1))
    height = int(rows[-1] - rows[0]) + 1
    if height < 12:
        return
    min_side = max(3, round(height * .20))
    max_bridge = max(2, round(height * .12))
    profile = ink.sum(axis=0)
    for start, end in runs(profile <= max_bridge):
        if (start < min_side or len(profile) - end < min_side
                or end - start > .42 * height):
            continue
        if min(profile[:start].max(), profile[end:].max()) < .30 * height:
            continue
        x = (start + end) // 2
        right = np.pad(ink[:, x], 1)
        # Diagonal contacts count as connected ink across the same cut.
        contact = ink[:, x - 1] & (right[:-2] | right[1:-1] | right[2:])
        bands = runs(contact)
        if len(bands) == 1 and bands[0][1] - bands[0][0] <= max_bridge:
            top, bottom = bands[0]
            yield x, top, bottom


def propose_join_cut(strip: np.ndarray, spans: list[tuple[int, int]], token: str,
                     detached_review: bool) -> dict | None:
    """Find one reviewable cut when one split accounts for the expected letters."""
    if len(token) < 2 or not token.isalpha() or len(spans) != len(token) - 1 + detached_review:
        return None
    widths = [right - left for left, right in spans]
    index = widths.index(max(widths))
    other_width = max(widths[:index] + widths[index + 1:], default=0)
    # A curved stroke in a normal-width letter can also have a thin profile.
    if widths[index] < 1.35 * other_width:
        return None
    left, right = spans[index]
    proposal = None
    for local_x, top, bottom in narrow_bridges(strip[:, left:right]):
        x = left + local_x
        after_index = index
        if detached_review:
            split = [*spans[:index], (left, x), (x, right), *spans[index + 1:]]
            grouped = group_detached_strokes(strip, split, token)
            if not grouped:
                continue
            after_index = next(
                (i for i, (before, after) in enumerate(zip(grouped, grouped[1:]))
                 if before[1] == x == after[0]),
                None,
            )
            if after_index is None:
                continue
        if proposal is not None:
            return None
        proposal = {"x": x, "top": top, "bottom": bottom, "after_index": after_index,
                    "reason": "A narrow ink connection separates two supported letter crops."}
    return proposal


BASELINE_ANCHORS = "ABCDEFGHIKLMNOPRSTUVWXYZabcdehiklmnorstuvwxz"


def rests_on_baseline(character: str) -> bool:
    return character in BASELINE_ANCHORS or character == "."


def place_glyph_baselines(glyphs: list[tuple[str, dict]]) -> None:
    """Seat baseline letters and estimate a local guide for descending ink."""
    anchors = [item["box"] for char, item in glyphs if char in BASELINE_ANCHORS]
    positions = [(left + right) / 2 for left, _, right, _ in anchors]
    bottoms = [bottom for _, _, _, bottom in anchors]
    for char, item in glyphs:
        left, _, right, bottom = item["box"]
        if rests_on_baseline(char):
            item["baseline"] = bottom
        elif anchors:
            item["baseline"] = round(float(np.interp((left + right) / 2, positions, bottoms)))


def extract_page(mask_png: bytes, text: str, *,
                 line_spans: list[tuple[int, int]] | None = None,
                 word_gap_ratio: float = WORD_GAP_HEIGHT_RATIO) -> dict:
    started = perf_counter()
    with Image.open(BytesIO(mask_png)) as page:
        ink = np.asarray(page.convert("L")) < 128
    guided_lines = line_spans is not None
    if not guided_lines:
        line_spans = find_line_spans(ink)
    lines, words, slots = [], [], {char: [] for char in sorted(set("".join(text.split())))}
    detected, strips = [], []
    column_spans, word_gap_limits = [], []
    expected = text.split()
    for top, bottom in line_spans:
        height = bottom - top
        strip = ink[top:bottom]
        if not strip.any():
            continue
        columns = runs(strip.any(axis=0))
        word_gap_limit = max(MIN_WORD_GAP, round(height * word_gap_ratio))
        word_spans = merge_runs(columns, word_gap_limit)
        column_spans.append(columns)
        word_gap_limits.append(word_gap_limit)
        # The median bottom of narrow runs is a first estimate of the writing line.
        bottoms = [np.where(strip[:, x0:x1])[0].max() + top + 1
                   for x0, x1 in columns]
        baseline = int(np.median(bottoms))
        lines.append({"box": [columns[0][0], top, columns[-1][1], bottom],
                      "baseline": baseline})
        strips.append((top, bottom, baseline))
        for left, right in word_spans:
            detected.append((left, top, right, bottom, baseline, None, None))
    usable_alignment = not guided_lines and len(detected) == len(expected)
    extra_region = None
    if not guided_lines and len(detected) == len(expected) + 1:
        region_lengths = [
            len(runs(ink[top:bottom, left:right].any(axis=0)))
            for left, top, right, bottom, *_ in detected
        ]
        extra_region = find_extra_region(region_lengths, expected)
    matches, skipped = [], []
    matched_spans = column_spans
    repair = repair_word_boundaries(column_spans, word_gap_limits, expected)
    if repair:
        matches = repair.matches
        usable_alignment = False
    elif not usable_alignment and extra_region is None:
        matched_spans = [find_character_spans(ink[top:bottom]) for top, bottom, _ in strips]
        matches, skipped = align_spans(matched_spans, expected)
    if matches:
        detected = []
        for match in matches:
            top, bottom, baseline = strips[match.line]
            parts = matched_spans[match.line][match.start:match.end]
            left, right = parts[0][0], parts[-1][1]
            token = expected[match.word] if match.certain else None
            detected.append((left, top, right, bottom, baseline, token,
                             [(start - left, end - left) for start, end in parts]))

    glyphs_by_line: dict[int, list[tuple[str, dict]]] = {}
    regrouped_words, stroke_reviews, cut_warnings = [], [], []
    for index, (left, top, right, bottom, baseline, token, parts) in enumerate(detected):
        word = {"id": index, "box": [left, top, right, bottom], "text": None,
                "status": "unmatched"}
        words.append(word)
        if usable_alignment:
            token = expected[index]
        elif extra_region is not None and index != extra_region:
            token = expected[index if index < extra_region else index - 1]
        if token is None:
            continue
        word["text"] = token
        strip = ink[top:bottom, left:right]
        columns = runs(strip.any(axis=0))
        grouped = group_detached_strokes(strip, columns, token) if len(token) > 1 else None
        if grouped:
            parts = grouped
            regrouped_words.append(token)
        elif parts is None:
            parts = [(0, right - left)] if len(token) == 1 else columns
        detached_review = grouped == []
        if detached_review or len(parts) != len(token):
            word["status"] = "review"
            if detached_review:
                word["reason"] = "Detached ink could not be assigned to one crop per letter."
                stroke_reviews.append(token)
            cut = propose_join_cut(strip, columns, token, detached_review)
            if cut is not None:
                cut["x"] += left
                cut["top"] += top
                cut["bottom"] += top
                word["proposed_cut"] = cut
                offset = cut["after_index"]
                cut_warnings.append(f"Proposed cut between {token[offset]} and {token[offset + 1]} in {token}.")
            continue
        word["status"] = "proposed"
        line_glyphs = glyphs_by_line.setdefault(top, [])
        for offset, (char, (x0, x1)) in enumerate(zip(token, parts)):
            yy = np.where(strip[:, x0:x1])[0]
            item = {
                "id": f"{index}-{offset}",
                "box": [x0 + left, int(yy.min()) + top, x1 + left, int(yy.max()) + top + 1],
                "baseline": baseline,
                "word_id": index,
            }
            slots[char].append(item)
            line_glyphs.append((char, item))
    for line_glyphs in glyphs_by_line.values():
        place_glyph_baselines(line_glyphs)
    warnings = []
    if extra_region is not None:
        warnings.append(f"Region {extra_region + 1} appears to be an extra word and was left unlabeled.")
    if skipped:
        warnings.append("Likely omitted prompt word: " + ", ".join(skipped) + ".")
    if repair and repair.rejoined:
        warnings.append("Two regions were rejoined across a wide gap inside a prompt word.")
    if repair and repair.separated:
        warnings.append("Two prompt words were separated at a narrow space inside one region.")
    if matches and any(not match.certain for match in matches):
        if repair:
            warnings.append("The spacing did not establish a word boundary. Its neighboring labels were withheld.")
        else:
            warnings.append("Some word labels were withheld because more than one alignment fit the ink.")
    if not usable_alignment and extra_region is None and not matches:
        warnings.append(
            f"Found {len(detected)} word regions for {len(expected)} expected words. "
            "Check the prompt, framing, and spacing between words."
        )
    if regrouped_words:
        warnings.append("Grouped detached strokes in " + ", ".join(dict.fromkeys(regrouped_words)) + ".")
    if stroke_reviews:
        warnings.append("Detached ink needs review in " + ", ".join(dict.fromkeys(stroke_reviews)) + ".")
    warnings.extend(cut_warnings)
    if any(word["status"] == "review" and "reason" not in word and "proposed_cut" not in word
           for word in words):
        warnings.append("Some word regions could not be split into the expected letters and punctuation.")
    glyphs = []
    for char, candidates in slots.items():
        slot = select_glyph_candidates(ink, char, candidates)
        if slot["selected"] is not None and slot["selected"] != candidates[0]["id"]:
            preferred = words[slot["candidates"][0]["word_id"]]["text"]
            earlier = words[candidates[0]["word_id"]]["text"]
            warnings.append(f"Preferred {char} in {preferred} over the crop with separate ink in {earlier}.")
        glyphs.append(slot)
    return {
        "lines": lines,
        "words": words,
        "expected_words": expected,
        "glyphs": glyphs,
        "warnings": warnings,
        "matching_parameters": {"min_word_gap_px": MIN_WORD_GAP, "word_gap_line_height_ratio": word_gap_ratio},
        "elapsed_ms": round((perf_counter() - started) * 1000, 1),
    }
