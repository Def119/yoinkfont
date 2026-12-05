from copy import deepcopy
from io import BytesIO
from math import cos, radians, sin, tan
from statistics import median
from time import perf_counter
from xml.etree import ElementTree

from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.svgLib import SVGPath
from fontTools.ttLib.tables._g_l_y_f import Glyph
from PIL import Image, ImageOps
import vtracer

from .font_style import CAP_HEIGHT_ANCHORS, align_capital, cap_height_guide, line_metrics, style_glyph
from .kerning import automatic_kerning


DEFAULT_SIDEBEARING = 35
UNITS_PER_EM = 1000


def trace_glyph(crop: Image.Image, scale: float, baseline: int):
    rgba = ImageOps.expand(crop.convert("L"), border=1, fill=255).convert("RGBA")
    trace = vtracer.Config(clustering="binary", hierarchical="cutout",
                          filter_speckle=0, mode="spline")
    svg = trace.convert_pixels(rgba.tobytes(), rgba.width, rgba.height)
    root = ElementTree.fromstring(svg)
    pen = TTGlyphPen(None)
    transformed = TransformPen(Cu2QuPen(pen, max_err=1.0),
                               (scale, 0, 0, -scale, DEFAULT_SIDEBEARING - scale, (baseline + 1) * scale))
    SVGPath.fromstring(ElementTree.tostring(root)).draw(transformed)
    return pen.glyph()


def adjust_glyph(glyph, metrics: dict[str, int], character: str) -> int:
    coordinates = glyph.coordinates
    left = glyph.xMin
    scale = metrics.get("scale_percent", 100) / 100
    angle = radians(-metrics.get("clockwise_degrees", 0))
    c, s = scale * cos(angle), scale * sin(angle)
    coordinates.translate((-left, 0))
    coordinates.transform(((c, s), (-s, c)))
    coordinates.toInt()
    target_left = left + metrics.get("left_spacing", 0)
    coordinates.translate((target_left - coordinates.calcBounds()[0], metrics.get("baseline_shift", 0)))
    glyph.recalcBounds(None)
    advance = glyph.xMax + DEFAULT_SIDEBEARING + metrics.get("right_spacing", 0)
    if not (1 <= advance <= 65535 and
            all(-32768 <= edge <= 32767 for edge in (glyph.xMin, glyph.yMin, glyph.xMax, glyph.yMax))):
        raise ValueError(f"Adjust the metrics for “{character}” to fit the font's coordinate and advance ranges.")
    return advance


def selected_crops(extraction: dict) -> dict:
    selected = {}
    for slot in extraction["glyphs"]:
        for candidate in slot["candidates"]:
            if candidate["id"] == slot["selected"]:
                selected[slot["character"]] = candidate
                break
    return selected


def page_candidates(extraction: dict, selected: dict) -> dict:
    candidates = {}
    for slot in extraction["glyphs"]:
        character = slot["character"]
        candidate = selected.get(character)
        if candidate and "replacement" in candidate:
            # Retain the page crop used for scale when this letter was replaced.
            candidate = slot.get("scale_crop")
        if candidate:
            candidates[character] = candidate
    return candidates


def read_crops(mask_png: bytes, candidates: dict) -> dict:
    crops = {}
    with Image.open(BytesIO(mask_png)) as image:
        for char, candidate in candidates.items():
            box = candidate["box"]
            crop = image.crop(box).convert("L")
            ink = ImageOps.invert(crop).getbbox()
            if ink:
                crops[char] = crop.crop(ink), candidate["baseline"] - box[1] - ink[1]
    return crops


def font_scale(crops: dict) -> float:
    if not crops:
        raise ValueError("The selected letters have no traceable outlines.")
    heights = [crop.height for char, (crop, _) in crops.items() if char in "acemnorsuvwxz"]
    if not heights:
        heights = [crop.height for crop, _ in crops.values()]
    return 500 / median(heights)


def measure_glyph(glyph, metrics: dict[str, int], character: str) -> int:
    glyph.recalcBounds(None)
    return adjust_glyph(glyph, metrics, character) if metrics else max(1, glyph.xMax + DEFAULT_SIDEBEARING)


def replacement_outline(candidate: dict):
    glyph = Glyph(bytes.fromhex(candidate["outline"]))
    glyph.expand(None)
    return glyph


def trace_selection(mask_png, extraction, selected, characters=None):
    active = selected if characters is None else {char: crop for char, crop in selected.items() if char in characters}
    needs_page = any("replacement" not in candidate for candidate in active.values())
    crops = read_crops(mask_png, page_candidates(extraction, selected)) if needs_page else {}
    scale = font_scale(crops) if crops else 1
    outlines = {}
    for char, candidate in active.items():
        if "replacement" in candidate:
            glyph = replacement_outline(candidate)
        elif char in crops:
            crop, baseline = crops[char]
            glyph = trace_glyph(crop, scale, baseline)
        else:
            continue
        if glyph.numberOfContours:
            outlines[char] = glyph
    return outlines


def preview_glyph_metrics(mask_png: bytes, extraction: dict, character: str, candidate: dict,
                          metrics: dict[str, int], settings: dict | None = None) -> dict:
    settings = settings or {}
    selected = selected_crops(extraction)
    selected[character] = candidate
    use_guide = settings.get("align_capitals") and character.isupper()
    include = character + CAP_HEIGHT_ANCHORS if use_guide and settings.get("cap_height_units") is None else character
    outlines = trace_selection(mask_png, extraction, selected, include)
    if character not in outlines:
        raise ValueError("The crop has no traceable outline.")
    original = outlines[character]
    guide = cap_height_guide(outlines, selected, settings) if use_guide else None

    def outline(glyph_metrics):
        glyph = deepcopy(original)
        align_capital(glyph, character, glyph_metrics, guide)
        advance = measure_glyph(glyph, glyph_metrics, character)
        if settings:
            glyph, advance, _ = style_glyph(glyph, advance, settings)
        pen = SVGPathPen(None)
        glyph.draw(pen, None)
        return {
            "path": pen.getCommands(),
            "bounds": [glyph.xMin, glyph.yMin, glyph.xMax, glyph.yMax],
            "advance": advance,
        }

    saved = candidate.get("metrics", {})
    draft = outline(metrics)
    try:
        reference = outline(saved) if saved != metrics else draft
    except ValueError:
        reference = None
    return {"saved": reference, "draft": draft}


def pair_kerning(font, mapping, advances, pairs):
    applied = {}
    rules = []
    for pair, adjustment in sorted(pairs.items()):
        left, right = (mapping.get(ord(char)) for char in pair)
        if left is None or right is None:
            continue
        # Keep a positive advance even if the first glyph's metrics were edited later.
        amount = max(1 - advances[left][0], adjustment)
        if amount:
            applied[pair] = amount
            rules.append(f"pos {left} {right} {amount};")
    if rules:
        features = "languagesystem DFLT dflt; languagesystem latn dflt; feature kern { "
        addOpenTypeFeaturesFromString(font, features + " ".join(rules) + " } kern;")
    return applied


def compile_font(mask_png: bytes, extraction: dict, family: str = "Yoinkfont Sample", *,
                 settings: dict | None = None, formats: tuple[str, ...] = ("ttf", "woff2")):
    started = perf_counter()
    settings = settings or {}
    selected = selected_crops(extraction)
    if not selected:
        raise ValueError("No usable letters are available to compile.")
    outlines = trace_selection(mask_png, extraction, selected)
    guide = cap_height_guide(outlines, selected, settings)
    cap_alignment = {"guide": guide, "manual": [], "skipped": []}
    glyphs = {name: TTGlyphPen(None).glyph() for name in (".notdef", "space")}
    advances = {".notdef": (500, 0), "space": (275, 0)}
    mapping = {32: "space"}
    weight_limited = []
    for char, glyph in outlines.items():
        metrics = selected[char].get("metrics", {})
        alignment = align_capital(glyph, char, metrics, guide)
        if alignment:
            cap_alignment[alignment].append(char)
        name = f"uni{ord(char):04X}"
        advance = measure_glyph(glyph, metrics, char)
        if settings:
            glyph, advance, limited = style_glyph(glyph, advance, settings)
            if limited:
                weight_limited.append(char)
        glyphs[name] = glyph
        advances[name] = (advance, glyph.xMin)
        mapping[ord(char)] = name
    if len(mapping) == 1:
        raise ValueError("The selected letters have no traceable outlines.")
    ascender = max(800, *(g.yMax for g in glyphs.values() if g.numberOfContours))
    descender = min(-250, *(g.yMin for g in glyphs.values() if g.numberOfContours))
    line_ascent, line_descent, gap = line_metrics(ascender, descender, settings.get("line_height_percent", 100))
    slant = settings.get("slant_degrees", 0)
    builder = FontBuilder(UNITS_PER_EM, isTTF=True)
    builder.setupGlyphOrder(list(glyphs))
    builder.setupCharacterMap(mapping)
    builder.setupGlyf(glyphs)
    builder.setupHorizontalMetrics(advances)
    builder.setupHorizontalHeader(ascent=line_ascent, descent=line_descent, lineGap=gap,
                                  caretSlopeRise=1000 if slant else 1, caretSlopeRun=round(1000 * tan(radians(slant))))
    postscript = "".join(char for char in family if char.isascii() and char.isalnum())
    builder.setupNameTable({"familyName": family, "styleName": "Regular",
                            "fullName": f"{family} Regular",
                            "psName": f"{postscript or 'Yoinkfont'}-Regular"})
    builder.setupOS2(sTypoAscender=line_ascent, sTypoDescender=line_descent, sTypoLineGap=gap,
                     usWinAscent=ascender, usWinDescent=-descender, version=4, fsSelection=0x80,
                     sCapHeight=guide or 0)
    builder.setupPost(italicAngle=-slant)
    bundles = automatic_kerning(glyphs, mapping, advances, settings)
    pairs = {pair: amount for bundle in bundles.values() for pair, amount in bundle.items()}
    pairs.update(settings.get("kerning", {}))
    applied_kerning = pair_kerning(builder.font, mapping, advances, pairs)
    builder.font.recalcTimestamp = False
    assets = {}
    for extension in formats:
        builder.font.flavor = None if extension == "ttf" else extension
        buffer = BytesIO()
        builder.save(buffer)
        assets[extension] = buffer.getvalue()
    character_status = {slot["character"]: "missing" for slot in extraction["glyphs"]}
    for character in selected:
        if ord(character) in mapping:
            character_status[character] = "replaced" if "replacement" in selected[character] else "extracted"
    report = {
        "family": family,
        "characters": character_status,
        "settings": settings,
        "kerning": applied_kerning,
        "kerning_bundle": bundles.get("T", {}),
        "kerning_bundles": bundles,
        "cap_alignment": cap_alignment,
        "line_height_units": line_ascent - line_descent + gap,
        "weight_limited": weight_limited,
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
