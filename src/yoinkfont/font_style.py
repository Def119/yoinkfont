from math import radians, tan
from statistics import median
from string import ascii_uppercase

from fontTools.misc.roundTools import otRound
from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from pathops import LineCap, LineJoin, Path, PathOp, PathOpsError, op, simplify


CAP_HEIGHT_ANCHORS = "EFHILT"
MIN_CAP_HEIGHT = 400
MAX_CAP_HEIGHT = 1600


def cap_height_guide(outlines, candidates, settings):
    if not settings.get("align_capitals"):
        return None
    if settings.get("cap_height_units") is not None:
        return settings["cap_height_units"]
    heights = []
    for character in CAP_HEIGHT_ANCHORS:
        if character not in outlines or candidates[character].get("review_reason"):
            continue
        glyph = outlines[character]
        glyph.recalcBounds(None)
        if MIN_CAP_HEIGHT <= glyph.yMax <= MAX_CAP_HEIGHT:
            heights.append(glyph.yMax)
    return otRound(median(heights)) if len(heights) >= 3 else None


def align_capital(glyph, character, metrics, guide):
    if guide is None or character not in ascii_uppercase:
        return None
    if "scale_percent" in metrics:
        return "manual"
    glyph.recalcBounds(None)
    # Round and pointed tops can extend slightly past the flat-cap guide.
    target = guide + (max(4, otRound(guide * .012)) if character in "ACGOQS" else 0)
    if glyph.yMax <= 0 or not .75 <= target / glyph.yMax <= 1.25:
        return "skipped"
    scale = target / glyph.yMax
    for index, (x, y) in enumerate(glyph.coordinates):
        if y > 0:
            glyph.coordinates[index] = (x, otRound(y * scale))
    return None


def contour_counts(path):
    directions = [contour.clockwise for contour in path.contours]
    return directions.count(True), directions.count(False)


def glyph_path(glyph):
    path = Path()
    glyph.draw(path.getPen(), None)
    return simplify(path, clockwise=True)


def stroke_path(path, radius):
    stroke = Path(path)
    stroke.stroke(radius * 2, LineCap.ROUND_CAP, LineJoin.ROUND_JOIN, 4)
    stroke.convertConicsToQuads(.5)
    return stroke


def change_weight(glyph, weight):
    """Offset the ink while retaining enclosed counters and detached marks."""
    try:
        source = glyph_path(glyph)
    except PathOpsError:
        return glyph, 0
    counts = contour_counts(source)
    radius = abs(weight)
    while radius:
        try:
            stroke = stroke_path(source, radius)
            result = op(source, stroke, PathOp.UNION if weight > 0 else PathOp.DIFFERENCE, clockwise=True)
            if contour_counts(result) == counts:
                pen = TTGlyphPen(None)
                result.draw(Cu2QuPen(pen, max_err=1.0))
                adjusted = pen.glyph()
                if adjusted.numberOfContours == sum(counts):
                    return adjusted, radius if weight > 0 else -radius
        except PathOpsError:
            pass
        radius //= 2
    return glyph, 0


def style_glyph(glyph, advance, settings):
    right = glyph.xMax
    weight = settings.get("weight", 0)
    applied_weight = weight
    if weight:
        glyph, applied_weight = change_weight(glyph, weight)
    slant = settings.get("slant_degrees", 0)
    if slant:
        glyph.coordinates.transform(((1, 0), (tan(radians(slant)), 1)))
        glyph.coordinates.toInt()
    if weight or slant:
        glyph.recalcBounds(None)
    advance = max(1, advance + glyph.xMax - right + settings.get("letter_spacing", 0))
    if (advance > 65535 or
            any(not -32768 <= edge <= 32767 for edge in (glyph.xMin, glyph.yMin, glyph.xMax, glyph.yMax))):
        raise ValueError("Adjust the font settings to keep the outlines and advances within TrueType ranges.")
    return glyph, advance, applied_weight != weight


def line_metrics(ascent, descent, height_percent):
    natural_height = ascent - descent
    height = round(natural_height * height_percent / 100)
    if height >= natural_height:
        return ascent, descent, height - natural_height
    ascender = round(ascent * height / natural_height)
    return ascender, ascender - height, 0
