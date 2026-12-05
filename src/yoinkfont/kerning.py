from math import floor
from string import ascii_lowercase

from pathops import Path, PathOp, PathOpsError, op

from .font_style import glyph_path, stroke_path


DEFAULT_T_KERNING = -80
DEFAULT_KERNING_BUNDLES = {"f": -80, "r": -80, "I": -60, "L": -60, "P": -80,
                           "q": -160, "F": -60, "V": -60, "W": -50, "Y": -60}
BUNDLE_FOLLOWERS = {
    **dict.fromkeys("TfrI", "aceopq"),
    **dict.fromkeys("PFVWY", "aceopq.,"),
    "L": "TVWYvw",
    "q": ascii_lowercase,
}
MIN_INK_CLEARANCE = 20


def bundle_pair(pair):
    return pair[1] in BUNDLE_FOLLOWERS.get(pair[0], "")


def inherit_kerning_bundles(settings, saved):
    """Keep bundle settings when an older client omits them."""
    inherited = {key: saved[key] for key in ("t_kerning", "kerning_bundles") if key in saved}
    return {**inherited, **settings}


def cleared_adjustment(keepout, right, advance, requested):
    def clears(adjustment):
        placed = right.transform(translateX=advance + adjustment)
        return not op(keepout, placed, PathOp.INTERSECTION).points

    requested = max(requested, 1 - advance)
    if clears(requested):
        return requested
    if requested >= 0 or not clears(0):
        return 0

    too_close, clear = requested, 0
    while clear - too_close > 1:
        trial = (too_close + clear) // 2
        if clears(trial):
            clear = trial
        else:
            too_close = trial
    return clear


def right_edge(path, bottom, top):
    left, _, right, _ = path.bounds
    band = Path()
    band.moveTo(left - 1, bottom)
    band.lineTo(right + 1, bottom)
    band.lineTo(right + 1, top)
    band.lineTo(left - 1, top)
    band.close()
    ink = op(path, band, PathOp.INTERSECTION)
    return ink.bounds[2] if ink.points else None


def outline_overhang(leading, path):
    left, bottom, right, top = path.bounds
    height = top - bottom
    if leading == "q":
        if bottom > -35 or top <= 0:
            return 0
        body = right_edge(path, 0, top + 1)
        descenders = [contour for contour in path.contours
                      if contour.bounds[1] <= -35 and contour.bounds[3] > 0]
        tails = [right_edge(contour, bottom - 1, 0) for contour in descenders]
        tail = max((edge for edge in tails if edge is not None), default=left)
        return tail - body if body is not None and tail >= right - 1 else 0
    if leading in "IL":
        stem = right_edge(path, bottom + height * .28, bottom + height * .66)
        edge = right_edge(path, bottom - 1, bottom + height * .18) if leading == "L" else right
    else:
        stem = right_edge(path, bottom + height * .12, bottom + height * .48)
        edge = right
    overhang = edge - stem if edge is not None and stem is not None else 0
    return overhang if overhang >= (right - left) * .08 else 0


def checked_bundle(glyphs, mapping, advances, leading, requested):
    left_name = mapping[ord(leading)]
    names = {leading + char: mapping[ord(char)] for char in BUNDLE_FOLLOWERS[leading] if ord(char) in mapping}
    results = dict.fromkeys(names, 0)
    if not requested or not names:
        return results
    try:
        geometry = clearance_geometry(glyphs[left_name], leading, requested)
        if geometry is None:
            return results
        keepout, requested = geometry
    except PathOpsError:
        return results

    for pair, right_name in names.items():
        try:
            right = glyph_path(glyphs[right_name])
            results[pair] = cleared_adjustment(keepout, right, advances[left_name][0], requested)
        except PathOpsError:
            # Keep the unadjusted pair if its outline cannot be checked.
            continue
    return results


def clearance_geometry(glyph, leading, requested):
    left = glyph_path(glyph)
    if leading != "T":
        overhang = outline_overhang(leading, left)
        if overhang < 35:
            return None
        if leading == "q":
            requested = max(requested, -floor(overhang))
    return op(left, stroke_path(left, MIN_INK_CLEARANCE), PathOp.UNION), requested


def variant_kerning(left, right, leading, advance, requested):
    if not requested:
        return 0
    try:
        geometry = clearance_geometry(left, leading, requested)
        if geometry is None:
            return 0
        keepout, amount = geometry
        return cleared_adjustment(keepout, glyph_path(right), advance, amount)
    except PathOpsError:
        return 0


def automatic_kerning(glyphs, mapping, advances, settings):
    amounts = {"T": settings.get("t_kerning", 0), **settings.get("kerning_bundles", {})}
    return {leading: checked_bundle(glyphs, mapping, advances, leading, amounts.get(leading, 0))
            for leading in BUNDLE_FOLLOWERS if ord(leading) in mapping}
