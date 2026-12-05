from math import radians, tan

from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from pathops import LineCap, LineJoin, Path, PathOp, PathOpsError, op, simplify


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
