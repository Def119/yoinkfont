"""Rank repeated ink crops and identify distinct alternate forms."""

from string import ascii_lowercase
from typing import NamedTuple

import numpy as np
from PIL import Image, ImageFilter


class InkShape(NamedTuple):
    size: tuple[int, int]
    pixels: np.ndarray
    nearby: np.ndarray


def substantial_components(mask: np.ndarray) -> int:
    """Count substantial eight-connected pieces, stopping after two."""
    rows, columns = mask.nonzero()
    remaining = set(zip(rows.tolist(), columns.tolist()))
    minimum = max(4, round(len(remaining) * .08))
    count = 0
    neighbors = ((-1, -1), (-1, 0), (-1, 1), (0, -1),
                 (0, 1), (1, -1), (1, 0), (1, 1))
    while remaining:
        stack = [remaining.pop()]
        area = 0
        while stack:
            y, x = stack.pop()
            area += 1
            for dy, dx in neighbors:
                pixel = (y + dy, x + dx)
                if pixel in remaining:
                    remaining.remove(pixel)
                    stack.append(pixel)
        if area >= minimum:
            count += 1
            if count == 2:
                break
    return count


def describe_ink(crop: np.ndarray) -> InkShape:
    gray = Image.fromarray(crop.astype(np.uint8) * 255)
    pixels = np.asarray(gray.resize((32, 32), Image.Resampling.BOX)) >= 128
    binary = Image.fromarray(pixels.astype(np.uint8))
    nearby = np.asarray(binary.filter(ImageFilter.MaxFilter(5)), dtype=bool)
    return InkShape(gray.size, pixels, nearby)


def overlapping_ink(first: InkShape, second: InkShape, minimum: float) -> bool:
    return (np.count_nonzero(first.pixels & second.nearby) >= minimum * first.pixels.sum()
            and np.count_nonzero(second.pixels & first.nearby) >= minimum * second.pixels.sum())


def comparable(first: InkShape, second: InkShape) -> bool:
    if any(min(a, b) < .75 * max(a, b) for a, b in zip(first.size, second.size)):
        return False
    return overlapping_ink(first, second, .90)


def same_form(first: InkShape, second: InkShape) -> bool:
    width, height = first.size
    other_width, other_height = second.size
    ratios = width * other_height, other_width * height
    return min(ratios) >= .85 * max(ratios) and overlapping_ink(first, second, .96)


def rank_candidates(character: str, candidates: list[dict], shapes: dict[str, InkShape]) -> list[dict]:
    # Dots and bars on these letters can be separate in complete handwriting.
    if len(candidates) < 2 or character not in ascii_lowercase or character in "fijt":
        return candidates
    components = {key: substantial_components(shape.pixels) for key, shape in shapes.items()}
    connected = [candidate for candidate in candidates if components[candidate["id"]] == 1]
    preferred, review = [], []
    replacement = None
    for candidate in candidates:
        key = candidate["id"]
        if components[key] != 2:
            preferred.append(candidate)
            continue
        match = next((peer for peer in connected if comparable(shapes[key], shapes[peer["id"]])), None)
        if match is None:
            preferred.append(candidate)
            continue
        review.append({**candidate, "review_reason":
                       "This crop has separate ink pieces and a similar occurrence has one connected main shape."})
        if candidate is candidates[0]:
            replacement = match
    if replacement is not None:
        preferred.remove(replacement)
        preferred.insert(0, replacement)
    return preferred + review


def select_glyph_candidates(ink: np.ndarray, character: str, candidates: list[dict]) -> dict:
    if len(candidates) < 2:
        return {"character": character, "candidates": candidates, "alternates": [],
                "selected": candidates[0]["id"] if candidates else None}

    shapes = {}
    for candidate in candidates:
        left, top, right, bottom = candidate["box"]
        shapes[candidate["id"]] = describe_ink(ink[top:bottom, left:right])

    ranked = rank_candidates(character, candidates, shapes)
    representatives = []
    reported = []
    for candidate in ranked:
        if "review_reason" in candidate:
            reported.append(candidate)
            continue
        key = candidate["id"]
        duplicate = next((prior for prior in representatives if same_form(shapes[key], shapes[prior])), None)
        if duplicate is None:
            representatives.append(key)
            reported.append(candidate)
        else:
            reported.append({**candidate, "duplicate_of": duplicate})

    # The prompt targets up to three usable forms, including the default.
    return {"character": character, "selected": ranked[0]["id"], "candidates": reported,
            "alternates": representatives[1:3]}
