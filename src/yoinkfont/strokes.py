"""Group small, offset strokes when their position and the prompt agree."""

from functools import lru_cache

import numpy as np


def attachment_letters(stem: tuple[int, int, int, int],
                       stroke: tuple[int, int, int, int], gap: int) -> str:
    left, top, right, bottom = stem
    height = bottom - top
    if height < 8 or right - left > height * .65 or gap > max(2, height * .24):
        return ""

    stroke_left, stroke_top, stroke_right, stroke_bottom = stroke
    width = stroke_right - stroke_left
    thickness = stroke_bottom - stroke_top
    if (max(width, thickness) <= height * .35
            and max(width, thickness) <= 2 * min(width, thickness)
            and 0 <= top - stroke_bottom <= height * .65):
        return "ij"
    center = (stroke_top + stroke_bottom) / 2
    if (thickness <= height * .22 and 2 * thickness <= width <= height * .75
            and top + height * .12 <= center <= top + height * .58):
        return "t"
    return ""


def group_detached_strokes(strip: np.ndarray, spans: list[tuple[int, int]],
                           token: str) -> list[tuple[int, int]] | None:
    """Return unique letter spans, an empty list for review, or None if inapplicable."""
    extra = len(spans) - len(token)
    if extra < 0 or not any(char in token for char in "ijt"):
        return None

    bounds = []
    for left, right in spans:
        rows = np.flatnonzero(strip[:, left:right].any(axis=1))
        bounds.append((left, int(rows[0]), right, int(rows[-1]) + 1))

    pairs = {}
    fragments = set()
    for start, (left, right) in enumerate(zip(bounds, bounds[1:])):
        gap = right[0] - left[2]
        # A preceding attachment reduces the prompt offset. With equal counts,
        # allow for one joined pair masking a detached stroke at either offset.
        nearby = token[max(0, start - extra):start + (1 if extra else 2)]
        for stroke_offset, stem, stroke in ((0, right, left), (1, left, right)):
            letters = attachment_letters(stem, stroke, gap)
            if any(char in letters for char in nearby):
                pairs[start] = (letters, start + 1 - stroke_offset)
                fragments.add(start + stroke_offset)
    if not fragments:
        return None
    if not extra:
        return []

    @lru_cache(maxsize=None)
    def paths(start: int, offset: int) -> tuple[tuple[tuple[int, int], ...], ...]:
        remaining = len(token) - offset
        if not remaining:
            return ((),) if start == len(spans) else ()
        if not remaining <= len(spans) - start <= 2 * remaining:
            return ()

        ends = []
        if start not in fragments:
            ends.append(start + 1)
        if start in pairs:
            letters, stem_index = pairs[start]
            if token[offset] in letters and stem_index not in fragments:
                ends.append(start + 2)
        matches = []
        for end in ends:
            box = (spans[start][0], spans[end - 1][1])
            for rest in paths(end, offset + 1):
                matches.append((box, *rest))
                if len(matches) == 2:
                    return tuple(matches)
        return tuple(matches)

    matches = paths(0, 0)
    return list(matches[0]) if len(matches) == 1 else []
