from pathops import PathOp, PathOpsError, op

from .font_style import glyph_path, stroke_path
from .kerning import MIN_INK_CLEARANCE, cleared_adjustment


MAX_GAP_PROBE = 180
MIN_GAP_IMPROVEMENT = 30


def contextual_crops(extraction, rules):
    """Resolve saved choices against the currently reviewed glyph slots."""
    slots = {slot["character"]: slot for slot in extraction["glyphs"] if slot["selected"]}
    resolved = {}
    for pair, candidate_id in sorted(rules.items()):
        first, second = pair
        if first not in slots or second not in slots:
            continue
        target = slots[second]
        for candidate in target["candidates"]:
            if candidate["id"] == candidate_id and candidate_id != target["selected"]:
                resolved[pair] = candidate
                break
    return resolved


def pair_clearance(keepout, right, advance):
    """Measure how far ink can move left before the clearance margin is crossed."""
    if op(keepout, right.transform(translateX=advance), PathOp.INTERSECTION).points:
        return None
    return -cleared_adjustment(keepout, right, advance, -MAX_GAP_PROBE)


def recommend_crop(left, default, advance, candidates):
    """Choose a clear crop only when it solves crowding or meaningfully narrows a gap."""
    try:
        left_path = glyph_path(left)
        default_path = glyph_path(default)
        _, bottom, _, top = left_path.bounds
        _, other_bottom, _, other_top = default_path.bounds
        if min(top, other_top) <= max(bottom, other_bottom):
            return None
        keepout = op(left_path, stroke_path(left_path, MIN_INK_CLEARANCE), PathOp.UNION)
        original = pair_clearance(keepout, default_path, advance)
    except PathOpsError:
        return None
    best = None
    best_gap = MAX_GAP_PROBE + 1 if original is None else original - MIN_GAP_IMPROVEMENT + 1
    for candidate, glyph, placement in candidates:
        try:
            right = glyph_path(glyph)
            _, other_bottom, _, other_top = right.bounds
            if min(top, other_top) <= max(bottom, other_bottom):
                continue
            gap = pair_clearance(keepout, right, placement)
        except PathOpsError:
            continue
        if gap is not None and gap < best_gap:
            best = candidate
            best_gap = gap
    if best is None:
        return None
    return {"candidate": best, "reason": "clearance" if original is None else "gap"}
