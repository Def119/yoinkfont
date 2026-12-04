from io import BytesIO
from statistics import median
from time import perf_counter
from xml.etree import ElementTree

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.pens.transformPen import TransformPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.svgLib import SVGPath
from PIL import Image, ImageOps
import vtracer


def trace_glyph(crop: Image.Image, scale: float, baseline: int):
    rgba = ImageOps.expand(crop.convert("L"), border=1, fill=255).convert("RGBA")
    trace = vtracer.Config(clustering="binary", hierarchical="cutout",
                          filter_speckle=0, mode="spline")
    svg = trace.convert_pixels(rgba.tobytes(), rgba.width, rgba.height)
    root = ElementTree.fromstring(svg)
    pen = TTGlyphPen(None)
    transformed = TransformPen(Cu2QuPen(pen, max_err=1.0),
                               (scale, 0, 0, -scale, 35 - scale, (baseline + 1) * scale))
    SVGPath.fromstring(ElementTree.tostring(root)).draw(transformed)
    return pen.glyph()


def compile_font(mask_png: bytes, extraction: dict, family: str = "Yoinkfont Sample"):
    started = perf_counter()
    selected = {}
    for slot in extraction["glyphs"]:
        for candidate in slot["candidates"]:
            if candidate["id"] == slot["selected"]:
                selected[slot["character"]] = candidate
                break
    if not selected:
        raise ValueError("No usable letters are available to compile.")
    crops = {}
    with Image.open(BytesIO(mask_png)) as image:
        for char, candidate in selected.items():
            box = candidate["box"]
            crop = image.crop(box).convert("L")
            ink = ImageOps.invert(crop).getbbox()
            if ink:
                crops[char] = crop.crop(ink), candidate["baseline"] - box[1] - ink[1]
    if not crops:
        raise ValueError("The selected letters have no traceable outlines.")
    heights = [crop.height for char, (crop, _) in crops.items() if char in "acemnorsuvwxz"]
    if not heights:
        heights = [crop.height for crop, _ in crops.values()]
    scale = 500 / median(heights)
    glyphs = {name: TTGlyphPen(None).glyph() for name in (".notdef", "space")}
    advances = {".notdef": (500, 0), "space": (275, 0)}
    mapping = {32: "space"}
    for char, (crop, baseline) in crops.items():
        glyph = trace_glyph(crop, scale, baseline)
        if glyph.numberOfContours == 0:
            continue
        glyph.recalcBounds(None)
        name = f"uni{ord(char):04X}"
        glyphs[name] = glyph
        advances[name] = (max(1, glyph.xMax + 35), glyph.xMin)
        mapping[ord(char)] = name
    if len(mapping) == 1:
        raise ValueError("The selected letters have no traceable outlines.")
    ascender = max(800, *(g.yMax for g in glyphs.values() if g.numberOfContours))
    descender = min(-250, *(g.yMin for g in glyphs.values() if g.numberOfContours))
    builder = FontBuilder(1000, isTTF=True)
    builder.setupGlyphOrder(list(glyphs))
    builder.setupCharacterMap(mapping)
    builder.setupGlyf(glyphs)
    builder.setupHorizontalMetrics(advances)
    builder.setupHorizontalHeader(ascent=ascender, descent=descender)
    postscript = "".join(char for char in family if char.isascii() and char.isalnum())
    builder.setupNameTable({"familyName": family, "styleName": "Regular",
                            "fullName": f"{family} Regular",
                            "psName": f"{postscript or 'Yoinkfont'}-Regular"})
    builder.setupOS2(sTypoAscender=ascender, sTypoDescender=descender,
                     usWinAscent=ascender, usWinDescent=-descender)
    builder.setupPost()
    builder.font.recalcTimestamp = False
    assets = {}
    for extension in ("ttf", "woff2"):
        builder.font.flavor = None if extension == "ttf" else extension
        buffer = BytesIO()
        builder.save(buffer)
        assets[extension] = buffer.getvalue()
    report = {
        "family": family,
        "characters": {slot["character"]: "extracted" if ord(slot["character"]) in mapping
                       else "missing" for slot in extraction["glyphs"]},
        "sizes": {ext: len(data) for ext, data in assets.items()},
        "elapsed_ms": round((perf_counter() - started) * 1000, 1),
    }
    return assets, report


def reference_extraction(annotations: list[dict]) -> dict:
    slots = {}
    for word in annotations:
        for letter in word["letters"]:
            char = letter["character"]
            slots.setdefault(char, {"character": char, "selected": "reference",
                                    "candidates": [{**letter, "id": "reference"}]})
    return {"glyphs": list(slots.values())}
