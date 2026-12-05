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
from fontTools.ttLib import TTFont
from fontTools.ttLib.tables._g_l_y_f import Glyph
from PIL import Image, ImageOps
import vtracer

from .alternates import contextual_crops, recommend_crop
from .font_style import CAP_HEIGHT_ANCHORS, align_capital, cap_height_guide, line_metrics, style_glyph
from .kerning import DEFAULT_KERNING_BUNDLES, DEFAULT_T_KERNING, automatic_kerning, variant_kerning
from .ligatures import joined_crops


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
    return trace_candidates(active, crops, scale)


def trace_candidates(candidates, crops, scale):
    outlines = {}
    for char, candidate in candidates.items():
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


def layout_features(font, mapping, advances, glyphs, variants, substitutions, ligatures, bundles, settings):
    manual = settings.get("kerning", {})
    pairs = {pair: amount for bundle in bundles.values() for pair, amount in bundle.items()}
    pairs.update(manual)
    bundle_amounts = {"T": settings.get("t_kerning", 0), **settings.get("kerning_bundles", {})}
    applied = {}
    kern = []
    for pair, adjustment in sorted(pairs.items()):
        left, right = (mapping.get(ord(char)) for char in pair)
        if left is None or right is None:
            continue
        followers = (right, substitutions[pair]) if pair in substitutions else (right,)
        for first in (left, *variants.get(pair[0], ())):
            for second in followers:
                amount = adjustment
                if (first, second) != (left, right) and pair not in manual:
                    amount = variant_kerning(glyphs[first], glyphs[second], pair[0], advances[first][0],
                                             bundle_amounts.get(pair[0], 0))
                amount = max(1 - advances[first][0], amount)
                if amount:
                    kern.append(f"pos {first} {second} {amount};")
                    if (first, second) == (left, right):
                        applied[pair] = amount
    calt = []
    for pair, alternate in substitutions.items():
        first, second = (mapping[ord(char)] for char in pair)
        preceding = " ".join((first, *variants.get(pair[0], ())))
        calt.append(f"sub [{preceding}] {second}' by {alternate};")
    liga = []
    for pair, joined in ligatures.items():
        first, second = (mapping[ord(char)] for char in pair)
        liga.append(f"sub {first} {second} by {joined};")
    if kern or calt or liga:
        features = "languagesystem DFLT dflt; languagesystem latn dflt; "
        for tag, rules in (("kern", kern), ("liga", liga), ("calt", calt)):
            if rules:
                features += f"feature {tag} {{ " + " ".join(rules) + f" }} {tag}; "
        addOpenTypeFeaturesFromString(font, features)
    return applied


def styled_alternates(mask, candidates, scale, guide, settings):
    photo_crops = {key: crop for key, crop in candidates.items() if "replacement" not in crop}
    outlines = trace_candidates(candidates, read_crops(mask, photo_crops) if photo_crops else {}, scale)
    for (character, candidate_id), glyph in outlines.items():
        metrics = candidates[character, candidate_id].get("metrics", {})
        align_capital(glyph, character, metrics, guide)
        advance = measure_glyph(glyph, metrics, character)
        glyph, advance, _ = style_glyph(glyph, advance, settings)
        yield character, candidate_id, glyph, advance


def contextual_outlines(mask, extraction, rules, mapping, scale, guide, settings, glyphs, advances):
    resolved = contextual_crops(extraction, rules)
    candidates = {(pair[1], candidate["id"]): candidate for pair, candidate in resolved.items()
                  if all(ord(char) in mapping for char in pair)}
    names = {}
    variants = {}
    for character, candidate_id, glyph, advance in styled_alternates(mask, candidates, scale, guide, settings):
        forms = variants.setdefault(character, [])
        name = f"{mapping[ord(character)]}.alt{len(forms) + 1}"
        forms.append(name)
        names[character, candidate_id] = name
        glyphs[name] = glyph
        advances[name] = (advance, glyph.xMin)
    substitutions = {pair: names[pair[1], candidate["id"]] for pair, candidate in resolved.items()
                     if all(ord(char) in mapping for char in pair) and (pair[1], candidate["id"]) in names}
    return variants, substitutions


def contextual_suggestion(mask, extraction, pair, scale, guide, settings, left, default, advance, kerning, bundles):
    target = next(slot for slot in extraction["glyphs"] if slot["character"] == pair[1])
    crops = {(pair[1], candidate["id"]): candidate for candidate in target["candidates"]
             if candidate["id"] != target["selected"]
             and not any(key in candidate for key in ("duplicate_of", "review_reason", "replacement"))}
    manual = settings.get("kerning", {})
    bundled = pair in bundles.get(pair[0], {})
    amount = (settings.get("t_kerning", 0) if pair[0] == "T"
              else settings.get("kerning_bundles", {}).get(pair[0], 0))
    candidates = []
    for _, candidate, glyph, _ in styled_alternates(mask, crops, scale, guide, settings):
        shift = variant_kerning(left, glyph, pair[0], advance, amount) if bundled and pair not in manual else kerning
        candidates.append((candidate, glyph, max(1, advance + shift)))
    suggestion = recommend_crop(left, default, max(1, advance + kerning), candidates) if candidates else None
    return {"pair": pair, **suggestion} if suggestion else None


def ligature_outlines(mask, extraction, rules, mapping, scale, settings, glyphs, advances):
    detected = joined_crops(mask, extraction, rules)
    crops = {pair: detected[word] for pair, word in sorted(rules.items())
             if detected.get(word, {}).get("pair") == pair and all(ord(char) in mapping for char in pair)}
    if not crops:
        return {}
    outlines = trace_candidates(crops, read_crops(mask, crops), scale)
    substitutions = {}
    for pair, glyph in outlines.items():
        name = "_".join(mapping[ord(char)] for char in pair)
        advance = measure_glyph(glyph, {}, pair)
        glyph, advance, _ = style_glyph(glyph, advance, settings)
        glyphs[name] = glyph
        advances[name] = (advance, glyph.xMin)
        substitutions[pair] = name
    return substitutions


def compile_font(mask_png: bytes, extraction: dict, family: str = "Yoinkfont Sample", *,
                 settings: dict | None = None, formats: tuple[str, ...] = ("ttf", "woff2"),
                 suggest_for: str | None = None):
    started = perf_counter()
    settings = settings or {}
    selected = selected_crops(extraction)
    if not selected:
        raise ValueError("No usable letters are available to compile.")
    crops = read_crops(mask_png, page_candidates(extraction, selected))
    scale = font_scale(crops) if crops else 1
    outlines = trace_candidates(selected, crops, scale)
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
    rules = settings.get("contextual_alternates", {})
    variants, substitutions = contextual_outlines(mask_png, extraction, rules, mapping, scale, guide, settings,
                                                   glyphs, advances)
    ligature_rules = settings.get("ligatures", {})
    ligatures = ligature_outlines(mask_png, extraction, ligature_rules, mapping, scale, settings, glyphs, advances)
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
    applied_kerning = layout_features(builder.font, mapping, advances, glyphs, variants, substitutions, ligatures,
                                      bundles, settings)
    suggestion = None
    if (suggest_for and len(suggest_for) == 2 and suggest_for not in rules and suggest_for not in ligatures
            and all(ord(char) in mapping for char in suggest_for)):
        left, right = (mapping[ord(char)] for char in suggest_for)
        suggestion = contextual_suggestion(mask_png, extraction, suggest_for, scale, guide, settings,
                                            glyphs[left], glyphs[right], advances[left][0],
                                            applied_kerning.get(suggest_for, 0), bundles)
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
        "contextual_alternates": {pair: rules[pair] for pair in substitutions},
        "inactive_contextual_alternates": sorted(set(rules) - substitutions.keys()),
        "contextual_suggestion": suggestion,
        "ligatures": {pair: ligature_rules[pair] for pair in ligatures},
        "cap_alignment": cap_alignment,
        "line_height_units": line_ascent - line_descent + gap,
        "weight_limited": weight_limited,
        "sizes": {ext: len(data) for ext, data in assets.items()},
        "elapsed_ms": round((perf_counter() - started) * 1000, 1),
    }
    return assets, report


def compile_automatic_woff2(mask: bytes, extraction: dict, family: str) -> bytes:
    settings = {"t_kerning": DEFAULT_T_KERNING, "kerning_bundles": DEFAULT_KERNING_BUNDLES}
    assets, _ = compile_font(mask, extraction, f"{family} Automatic", settings=settings, formats=("woff2",))
    return assets["woff2"]


def font_line_height(payload: bytes) -> int:
    with TTFont(BytesIO(payload)) as font:
        header = font["hhea"]
        return header.ascent - header.descent + header.lineGap


def reference_extraction(annotations: list[dict]) -> dict:
    slots = {}
    for word in annotations:
        for letter in word["letters"]:
            char = letter["character"]
            slots.setdefault(char, {"character": char, "selected": "reference",
                                    "candidates": [{**letter, "id": "reference"}]})
    return {"glyphs": list(slots.values())}
