from pathops import PathOp, PathOpsError, op

from .font_style import glyph_path, stroke_path


DEFAULT_T_KERNING = -80
T_BUNDLE_PAIRS = ("Ta", "Tc", "Te", "To", "Tp", "Tq")
MIN_INK_CLEARANCE = 20


def inherit_t_kerning(settings, saved):
    """Keep the bundle setting when an older client omits it."""
    if "t_kerning" not in settings and "t_kerning" in saved:
        return {**settings, "t_kerning": saved["t_kerning"]}
    return settings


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


def t_bundle(glyphs, mapping, advances, requested):
    left_name = mapping.get(ord("T"))
    if left_name is None:
        return {}
    names = {pair: mapping[ord(pair[1])] for pair in T_BUNDLE_PAIRS if ord(pair[1]) in mapping}
    results = dict.fromkeys(names, 0)
    if not requested or not names:
        return results
    try:
        left = glyph_path(glyphs[left_name])
        keepout = op(left, stroke_path(left, MIN_INK_CLEARANCE), PathOp.UNION)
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
