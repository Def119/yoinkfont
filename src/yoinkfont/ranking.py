"""Prefer continuous ink when comparable crops are available for a letter."""

from string import ascii_lowercase
from typing import NamedTuple

import numpy as np
from PIL import Image, ImageFilter


class InkShape(NamedTuple):
    size: tuple[int, int]
    pixels: np.ndarray
    nearby: np.ndarray
    components: int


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
    return InkShape(gray.size, pixels, nearby, substantial_components(pixels))


def comparable(first: InkShape, second: InkShape) -> bool:
    if any(min(a, b) < .75 * max(a, b) for a, b in zip(first.size, second.size)):
        return False
    return (np.count_nonzero(first.pixels & second.nearby) >= .90 * first.pixels.sum()
            and np.count_nonzero(second.pixels & first.nearby) >= .90 * second.pixels.sum())


def rank_candidates(ink: np.ndarray, character: str, candidates: list[dict]) -> list[dict]:
    # Dots and bars on these letters can be separate in complete handwriting.
    if len(candidates) < 2 or character not in ascii_lowercase or character in "fijt":
        return candidates
    shapes = []
    for candidate in candidates:
        left, top, right, bottom = candidate["box"]
        shapes.append(describe_ink(ink[top:bottom, left:right]))
    connected = [(candidate, shape) for candidate, shape in zip(candidates, shapes, strict=True)
                 if shape.components == 1]
    preferred, review = [], []
    replacement = None
    for candidate, shape in zip(candidates, shapes, strict=True):
        if shape.components != 2:
            preferred.append(candidate)
            continue
        match = next((peer for peer, peer_shape in connected if comparable(shape, peer_shape)), None)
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
