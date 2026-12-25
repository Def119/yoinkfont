from io import BytesIO
from string import ascii_lowercase, ascii_uppercase

import numpy as np
import pytest
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw

from yoinkfont.alignment import align_spans
from yoinkfont.compiler import compile_font, reference_extraction, trace_glyph
from yoinkfont.extract import extract_page, find_line_spans, merge_runs, place_glyph_baselines, runs
from yoinkfont.fixture import sample_page
from yoinkfont.font_style import align_capital
from yoinkfont.kerning import checked_bundle
from yoinkfont.preprocess import ImageIssue, png, prepare_page
from yoinkfont.prompts import PARAGRAPH, coverage, expected_text
from yoinkfont.ranking import select_glyph_candidates
from yoinkfont.recovery import recover_blue_ink
from yoinkfont.strokes import group_detached_strokes


def test_base_prompt_and_optional_coverage():
    assert len(PARAGRAPH.split()) == 37
    counts = coverage(PARAGRAPH)
    assert all(counts[letter] >= 2 for letter in ascii_lowercase)
    assert set(counts).intersection(ascii_uppercase) == set("CEILMT")
    text = expected_text(["digits_punctuation", "capitals"])
    assert text.splitlines()[0] == PARAGRAPH
    assert set(ascii_uppercase + "0123456789").issubset(coverage(text))
    with pytest.raises(ValueError):
        expected_text(["capitals", "capitals"])


def test_rotated_photo_with_shadow():
    payload, _ = sample_page()
    with Image.open(BytesIO(payload)) as image:
        multiplier = np.linspace(0.56, 1, image.width)[None, :, None]
        pixels = (np.asarray(image) * multiplier).astype(np.uint8)
        rotated = Image.fromarray(pixels).transpose(Image.Transpose.ROTATE_90)
        exif = rotated.getexif()
        exif[274] = 6
        buffer = BytesIO()
        rotated.save(buffer, "JPEG", exif=exif.tobytes())
        images, info = prepare_page(buffer.getvalue())
        assert (info["width"], info["height"]) == image.size
    assert info["ink_fraction"] > .03
    with Image.open(BytesIO(images["original"])) as oriented:
        assert not oriented.getexif()


def perspective_fixture(image: Image.Image) -> Image.Image:
    width, height = image.size
    photo_size = round(1.2 * width), round(1.25 * height)
    photo_width, photo_height = photo_size
    # Centered trapezoid whose width varies from 60% to 85% of the photo.
    top = .1 * photo_height
    span = .8 * photo_height
    top_width, bottom_width = .60 * photo_width, .85 * photo_width
    slope = (bottom_width - top_width) / span
    intercept = top_width - slope * top
    coefficients = (
        width / intercept, width * slope / (2 * intercept),
        width * (intercept - photo_width) / (2 * intercept),
        0, height * bottom_width / (span * intercept), -height * bottom_width * top / (span * intercept),
        0, slope / intercept,
    )
    return image.transform(photo_size, Image.Transform.PERSPECTIVE, coefficients,
                           Image.Resampling.BICUBIC, fillcolor=(50, 55, 52))


def test_visible_trapezoid_is_rectified_before_word_matching():
    payload, annotations = sample_page()
    with Image.open(BytesIO(payload)) as page:
        warped = perspective_fixture(page.convert("RGB"))
    assets, info = prepare_page(png(warped))
    assert info["perspective_corrected"] is True
    assert info["width"] < warped.width
    assert info["height"] < warped.height
    for source in assets.values():
        with Image.open(BytesIO(source)) as image:
            assert image.size == (info["width"], info["height"])
    extraction = extract_page(assets["mask"], PARAGRAPH)
    assert [word["text"] for word in extraction["words"]] == [word["text"] for word in annotations]
    assert all(slot["selected"] for slot in extraction["glyphs"])


def test_clipped_page_does_not_trigger_perspective_crop():
    payload, _ = sample_page()
    with Image.open(BytesIO(payload)) as page:
        warped = perspective_fixture(page.convert("RGB"))
    clipped = warped.crop((0, round(.17 * warped.height), warped.width, warped.height))
    _, info = prepare_page(png(clipped))
    assert info["perspective_corrected"] is False
    assert (info["width"], info["height"]) == clipped.size


@pytest.mark.parametrize("angle", [-2, 2])
def test_small_in_plane_rotation_preserves_generated_word_matches(angle):
    payload, annotations = sample_page()
    with Image.open(BytesIO(payload)) as page:
        tilted = page.rotate(angle, Image.Resampling.BICUBIC, fillcolor=page.getpixel((0, 0)))
    assets, info = prepare_page(png(tilted))
    assert info["deskew_angle_deg"] == pytest.approx(-angle, abs=.25)
    for source in assets.values():
        with Image.open(BytesIO(source)) as image:
            assert image.size == (info["width"], info["height"])
    extraction = extract_page(assets["mask"], PARAGRAPH)
    assert [word["text"] for word in extraction["words"]] == [word["text"] for word in annotations]
    assert all(slot["selected"] for slot in extraction["glyphs"])


@pytest.mark.parametrize("payload", [b"unreadable", png(Image.new("L", (400, 300), 255))])
def test_invalid_photo_provides_a_retake_reason(payload):
    with pytest.raises(ImageIssue):
        prepare_page(payload)


@pytest.mark.parametrize("footers", [[], ["capitals", "digits_punctuation"]])
def test_sample_alignment_and_font_formats(footers):
    payload, annotations = sample_page(footers)
    images, info = prepare_page(payload)
    assert info["deskew_angle_deg"] == 0
    assert info["perspective_corrected"] is False
    extraction = extract_page(images["mask"], expected_text(footers))
    assert extraction["warnings"] == []
    assert [word["text"] for word in extraction["words"]] == [word["text"] for word in annotations]
    for slot in extraction["glyphs"]:
        assert slot["selected"]
        for candidate in slot["candidates"]:
            word_id, offset = map(int, candidate["id"].split("-"))
            label = annotations[word_id]["letters"][offset]
            assert label["character"] == slot["character"]
            assert all(abs(actual - expected) < 5
                       for actual, expected in zip(candidate["box"], label["box"]))
    assets, report = compile_font(images["mask"], extraction)
    reference, _ = compile_font(images["mask"], reference_extraction(annotations))
    with TTFont(BytesIO(assets["ttf"])) as ttf, TTFont(BytesIO(assets["woff2"])) as woff2:
        assert ttf.getBestCmap() == woff2.getBestCmap()
        assert ttf["hmtx"].metrics == woff2["hmtx"].metrics
        assert ttf["glyf"][ttf.getBestCmap()[ord("g")]].yMin < 0
        assert abs(ttf["glyf"][ttf.getBestCmap()[ord("T")]].yMin) < 50
        assert ttf["glyf"][ttf.getBestCmap()[ord("o")]].numberOfContours == 2
    assert reference["woff2"]
    assert set(report["characters"].values()) == {"extracted"}


def test_trace_preserves_hole_and_disconnected_ink():
    mask = Image.new("L", (40, 40), 255)
    draw = ImageDraw.Draw(mask)
    draw.ellipse((8, 12, 28, 34), fill=0)
    draw.ellipse((12, 16, 24, 30), fill=255)
    draw.rectangle((16, 1, 20, 5), fill=0)
    glyph = trace_glyph(mask, 20, 34)
    assert glyph.numberOfContours == 3


def test_capital_alignment_preserves_width_and_descender_and_skips_outliers():
    mask = Image.new("L", (36, 48), 255)
    draw = ImageDraw.Draw(mask)
    draw.ellipse((3, 3, 30, 28), fill=0)
    draw.ellipse((8, 8, 25, 23), fill=255)
    draw.line((19, 22, 29, 38), fill=0, width=4)
    glyph = trace_glyph(mask, 20, 30)
    glyph.recalcBounds(None)
    original = list(glyph.coordinates)
    baseline_depth = glyph.yMin
    assert baseline_depth < 0
    assert align_capital(glyph, "Q", {}, 1600) == "skipped"
    assert list(glyph.coordinates) == original

    guide = glyph.yMax + 40
    assert align_capital(glyph, "Q", {}, guide) is None
    glyph.recalcBounds(None)
    assert glyph.yMax > guide
    assert glyph.yMin == baseline_depth
    for (before_x, before_y), (after_x, after_y) in zip(original, glyph.coordinates, strict=True):
        assert before_x == after_x
        if before_y <= 0:
            assert before_y == after_y


def test_t_bundle_keeps_clearance_with_a_descender_and_a_tall_stroke():
    def polygon(points):
        pen = TTGlyphPen(None)
        pen.moveTo(points[0])
        for point in points[1:]:
            pen.lineTo(point)
        pen.closePath()
        return pen.glyph()

    def rectangle(left, bottom, right, top):
        return polygon([(left, bottom), (left, top), (right, top), (right, bottom)])

    glyphs = {
        "T": polygon([(0, 710), (450, 710), (450, 620), (270, 620), (270, 0),
                      (180, 0), (180, 620), (0, 620)]),
        "o": rectangle(10, 0, 150, 480),
        "a": rectangle(-25, 0, 150, 650),
        "q": rectangle(10, -120, 150, 480),
        "p": rectangle(-60, -120, 150, 650),
        "b": rectangle(10, 0, 150, 710),
    }
    mapping = {ord(char): char for char in glyphs}
    advances = {"T": (520, 0)}
    assert checked_bundle(glyphs, mapping, advances, "T", -80) == {"Ta": -25, "To": -80, "Tp": 0, "Tq": -80}

    # A user can widen the T spacing to clear the same stroke on recompilation.
    advances["T"] = (560, 0)
    assert checked_bundle(glyphs, mapping, advances, "T", -80)["Tp"] == -30
    assert checked_bundle(glyphs, mapping, advances, "T", 0) == {"Ta": 0, "To": 0, "Tp": 0, "Tq": 0}


def test_q_bundle_requires_a_rightward_tail_and_checks_the_following_descender():
    def stroke_shape(points):
        pen = TTGlyphPen(None)
        pen.moveTo(points[0])
        for point in points[1:]:
            pen.lineTo(point)
        pen.closePath()
        return pen.glyph()

    glyphs = {
        "q": stroke_shape([(0, 500), (400, 500), (400, -150), (700, -150),
                           (700, -225), (280, -225), (280, 30), (0, 30)]),
        "u": stroke_shape([(20, 0), (20, 480), (300, 480), (300, 0)]),
        "j": stroke_shape([(20, -225), (20, 480), (80, 480), (80, -225)]),
    }
    mapping = {ord(character): character for character in glyphs}
    advances = {"q": (735, 0)}
    result = checked_bundle(glyphs, mapping, advances, "q", -80)
    assert result["qu"] == -80
    assert result["qj"] == -35
    glyphs["q"] = stroke_shape([(0, 500), (400, 500), (400, -225), (280, -225), (280, 30), (0, 30)])
    advances["q"] = (435, 0)
    assert checked_bundle(glyphs, mapping, advances, "q", -80) == {"qj": 0, "qq": 0, "qu": 0}


def test_glyph_baselines_follow_local_ink_without_lifting_descenders():
    glyphs = [
        ("T", {"box": [0, 2, 10, 20], "baseline": 28}),
        ("q", {"box": [20, 10, 30, 33], "baseline": 28}),
        ("x", {"box": [40, 14, 50, 24], "baseline": 28}),
        (".", {"box": [56, 19, 61, 23], "baseline": 28}),
    ]
    place_glyph_baselines(glyphs)

    assert [item["baseline"] for _, item in glyphs] == [20, 22, 24, 23]


def test_page_edges_and_specks_do_not_join_text_lines():
    ink = np.zeros((500, 360), dtype=bool)
    ink[50:90, 25:310] = True
    ink[160:203, 25:310] = True
    ink[299:345, 25:140] = True
    ink[65:320, 2:6] = True
    ink[8:370, -4:] = True
    ink[123:126, 160:163] = True
    ink[48:50, 144] = True

    assert find_line_spans(ink) == [(48, 90), (160, 203), (299, 345)]


def test_inset_page_edge_does_not_merge_the_generated_photo():
    payload, annotations = sample_page()
    clean, _ = prepare_page(payload)
    baseline = extract_page(clean["mask"], PARAGRAPH)
    expected_words = [word["text"] for word in annotations]
    assert [word["text"] for word in baseline["words"]] == expected_words

    with Image.open(BytesIO(payload)) as page:
        page = page.convert("RGB")
    # A dark border just inside the image margin spans all text rows.
    ImageDraw.Draw(page).rectangle((25, 0, 45, page.height - 1), fill="black")
    assets, _ = prepare_page(png(page))
    extraction = extract_page(assets["mask"], PARAGRAPH)
    selected = sum(bool(slot["selected"]) for slot in extraction["glyphs"])

    assert [word["text"] for word in extraction["words"]] == expected_words
    assert len(extraction["lines"]) == len(baseline["lines"])
    assert selected == 34


def test_blue_ink_recovery_preserves_generated_word_order():
    payload, annotations = sample_page()
    assets, _ = prepare_page(payload)
    with Image.open(BytesIO(assets["mask"])) as mask:
        blue_page = Image.new("RGB", mask.size, (60, 70, 130))
        blue_page.paste("white", mask=mask)
    assets["original"] = png(blue_page)
    recovered = recover_blue_ink(assets, PARAGRAPH)
    assert recovered is not None
    _, extraction = recovered
    assert [word["text"] for word in extraction["words"]] == [word["text"] for word in annotations]
    assert sum(bool(slot["selected"]) for slot in extraction["glyphs"]) == 34


def test_omitted_word_does_not_shift_later_glyphs():
    payload, annotations = sample_page()
    omitted = next(word for word in annotations if word["text"] == "joyful")
    with Image.open(BytesIO(payload)) as page:
        draw = ImageDraw.Draw(page)
        for letter in omitted["letters"]:
            draw.rectangle(letter["box"], fill=page.getpixel((0, 0)))
        images, _ = prepare_page(png(page))
    extraction = extract_page(images["mask"], PARAGRAPH)
    assert extraction["warnings"] == ["Likely omitted prompt word: joyful."]
    assert not any(word["text"] == "joyful" for word in extraction["words"])
    for word in ("laugh", "felt", "people."):
        expected = next(item for item in annotations if item["text"] == word)
        match = next(item for item in extraction["words"] if item["text"] == word)
        assert abs(match["box"][0] - expected["letters"][0]["box"][0]) < 6
        assert match["status"] == "proposed"


def test_equally_plausible_omission_does_not_label_ambiguous_word():
    lines = [[(0, 5), (10, 15), (20, 25)],
             [(x, x + 4) for x in range(0, 120, 8)]]
    expected = ["cat", "dog", "abcdefghijklmno"]
    matches, skipped = align_spans(lines, expected)
    assert matches[0].line == 0
    assert not matches[0].certain
    assert matches[1].line == 1
    assert matches[1].certain
    assert skipped == []


@pytest.mark.parametrize("extra_word", ["Today", "bright", "people."])
def test_extra_word_does_not_shift_other_glyphs(extra_word):
    payload, annotations = sample_page()
    images, _ = prepare_page(payload)
    prompt = [word["text"] for word in annotations]
    extra_index = prompt.index(extra_word)
    del prompt[extra_index]
    extraction = extract_page(images["mask"], " ".join(prompt))

    assert extraction["warnings"] == [
        f"Region {extra_index + 1} appears to be an extra word and was left unlabeled."
    ]
    for index, (word, annotation) in enumerate(zip(extraction["words"], annotations, strict=True)):
        assert abs(word["box"][0] - annotation["letters"][0]["box"][0]) < 6
        if index == extra_index:
            assert word["text"] is None
            assert word["status"] == "unmatched"
        else:
            assert word["text"] == annotation["text"]
            assert word["status"] == "proposed"

    candidates = {item["id"]: (slot["character"], item["box"])
                  for slot in extraction["glyphs"] for item in slot["candidates"]}
    assert len(candidates) == sum(map(len, prompt))
    for index, annotation in enumerate(annotations):
        if index == extra_index:
            assert not any(candidate.startswith(f"{index}-") for candidate in candidates)
            continue
        for offset, letter in enumerate(annotation["letters"]):
            character, box = candidates[f"{index}-{offset}"]
            assert character == letter["character"]
            assert all(abs(actual - expected) < 6
                       for actual, expected in zip(box, letter["box"], strict=True))


def test_ambiguous_extra_word_withholds_positional_labels():
    payload, _ = sample_page()
    images, _ = prepare_page(payload)
    result = extract_page(images["mask"], PARAGRAPH.replace("jazz ", ""))
    assert any("37 word regions" in warning for warning in result["warnings"])
    assert all(word["text"] is None for word in result["words"])
    assert not any(slot["selected"] for slot in result["glyphs"])


def word_spacing_fixture(split_word: bool, close_words: bool, gap: int = 14):
    payload, annotations = sample_page()
    with Image.open(BytesIO(payload)) as page:
        spaced = Image.new("RGB", page.size, page.getpixel((0, 0)))
        and_start = annotations[2]["letters"][0]["box"][0]
        maya_end = annotations[1]["letters"][-1]["box"][2]
        close_shift = maya_end + gap - and_start if close_words else 0
        for word_index, word in enumerate(annotations):
            for offset, letter in enumerate(word["letters"]):
                left, top, right, bottom = letter["box"]
                shift = close_shift if 2 <= word_index < 9 else 0
                after_split = (word_index == 4 and offset >= 2) or 4 < word_index < 9
                if split_word and after_split:
                    shift += 28
                spaced.paste(page.crop(letter["box"]), (left + shift, top))
                letter["box"] = (left + shift, top, right + shift, bottom)
    return png(spaced), annotations


@pytest.mark.parametrize(("split_word", "close_words"), [(True, False), (False, True), (True, True)])
def test_word_boundaries_recover_after_a_spacing_change(split_word, close_words):
    payload, annotations = word_spacing_fixture(split_word, close_words)
    images, _ = prepare_page(payload)
    with Image.open(BytesIO(images["mask"])) as mask:
        ink = np.asarray(mask.convert("L")) < 128
    top, bottom = find_line_spans(ink)[0]
    columns = runs(ink[top:bottom].any(axis=0))
    assert len(merge_runs(columns, max(7, round((bottom - top) * .47)))) == (
        9 + split_word - close_words
    )

    extraction = extract_page(images["mask"], PARAGRAPH)
    assert [word["text"] for word in extraction["words"]] == [word["text"] for word in annotations]
    assert all(word["status"] == "proposed" for word in extraction["words"])
    assert any("rejoined" in warning for warning in extraction["warnings"]) == split_word
    assert any("separated" in warning for warning in extraction["warnings"]) == close_words
    assert sum(len(slot["candidates"]) for slot in extraction["glyphs"]) == len("".join(PARAGRAPH.split()))
    for slot in extraction["glyphs"]:
        for candidate in slot["candidates"]:
            word_id, offset = map(int, candidate["id"].split("-"))
            label = annotations[word_id]["letters"][offset]
            assert slot["character"] == label["character"]
            assert all(abs(actual - expected) < 5
                       for actual, expected in zip(candidate["box"], label["box"], strict=True))


def test_close_word_boundary_with_weak_spacing_withholds_neighboring_letters():
    payload, _ = word_spacing_fixture(split_word=True, close_words=True, gap=4)
    images, _ = prepare_page(payload)
    extraction = extract_page(images["mask"], PARAGRAPH)

    words = extraction["words"]
    assert [word["text"] for word in words[:5]] == ["Today", None, None, "I", "packed"]
    assert [word["status"] for word in words[1:3]] == ["unmatched", "unmatched"]
    assert any("spacing" in warning and "withheld" in warning for warning in extraction["warnings"])
    assert all(item["word_id"] not in {1, 2}
               for slot in extraction["glyphs"] for item in slot["candidates"])


def detached_stroke_fixture():
    payload, annotations = sample_page()
    words = {word["text"]: word for word in annotations}
    with Image.open(BytesIO(payload)) as original:
        image = original.copy()
    paper = image.getpixel((0, 0))
    draw = ImageDraw.Draw(image)
    for token, offset in (("quick", 2), ("jazz", 0)):
        letter = words[token]["letters"][offset]
        left, top, right, bottom = letter["box"]
        ink_rows = (np.asarray(image.crop(letter["box"])) != paper).any(axis=(1, 2))
        dot_start, dot_end = runs(ink_rows)[0]
        dot = (left, top + dot_start, right, top + dot_end)
        patch = image.crop(dot)
        dot_columns = runs((np.asarray(patch) != paper).any(axis=(0, 2)))
        patch = patch.crop((dot_columns[0][0], 0, dot_columns[-1][1], patch.height))
        draw.rectangle((left, dot[1], right - 1, dot[3] - 1), fill=paper)
        dot_left = left - patch.width - 3
        image.paste(patch, (dot_left, dot[1]))
        letter["box"] = (dot_left, top, right, bottom)
    letter = words["past"]["letters"][-1]
    left, top, right, bottom = letter["box"]
    draw.rectangle((left, top, right - 1, bottom - 1), fill=paper)
    draw.rectangle((left + 2, top, left + 5, bottom - 1), fill="#182a40")
    draw.rectangle((left + 8, top + 7, left + 15, top + 9), fill="#182a40")
    letter["box"] = (left + 2, top, left + 16, bottom)
    return png(image), annotations


def quick_join_fixture(bridge_width: int = 2, detached_dot: bool = False):
    payload, annotations = detached_stroke_fixture() if detached_dot else sample_page()
    quick = next(word for word in annotations if word["text"] == "quick")
    c, k = quick["letters"][-2:]
    with Image.open(BytesIO(payload)) as image:
        y = c["baseline"] - 4
        ImageDraw.Draw(image).line((c["box"][2] - 4, y, k["box"][0] + 8, y),
                                   fill="#182a40", width=bridge_width)
        return png(image), quick


def test_offset_dots_and_crossbar_stay_with_their_glyphs_through_export():
    payload, annotations = detached_stroke_fixture()
    images, _ = prepare_page(payload)
    extraction = extract_page(images["mask"], PARAGRAPH)
    assert all(word["status"] == "proposed" for word in extraction["words"])
    assert extraction["warnings"] == ["Grouped detached strokes in quick, past, jazz."]
    assert sum(len(slot["candidates"]) for slot in extraction["glyphs"]) == len("".join(PARAGRAPH.split()))
    assets, _ = compile_font(images["mask"], extraction)
    with Image.open(BytesIO(images["mask"])) as mask, TTFont(BytesIO(assets["ttf"])) as font:
        for character, token in (("i", "quick"), ("j", "jazz"), ("t", "past")):
            slot = next(slot for slot in extraction["glyphs"] if slot["character"] == character)
            candidate = next(item for item in slot["candidates"] if item["id"] == slot["selected"])
            word_id, offset = map(int, candidate["id"].split("-"))
            assert annotations[word_id]["text"] == token
            letter = annotations[word_id]["letters"][offset]
            assert all(abs(actual - expected) <= 1
                       for actual, expected in zip(candidate["box"], letter["box"], strict=True))
            assert len(runs((np.asarray(mask.crop(candidate["box"])) < 128).any(axis=0))) == 2
            assert font["glyf"][font.getBestCmap()[ord(character)]].numberOfContours == 2


def test_detached_dot_does_not_hide_a_joined_pair():
    payload, annotated = quick_join_fixture(detached_dot=True)
    images, _ = prepare_page(payload)
    extraction = extract_page(images["mask"], PARAGRAPH)
    quick = next(word for word in extraction["words"] if word["text"] == "quick")
    following = extraction["words"][quick["id"] + 1]

    assert quick["status"] == "review"
    assert "Detached ink" in quick["reason"]
    cut = quick["proposed_cut"]
    assert cut["after_index"] == 3
    assert annotated["letters"][3]["box"][2] <= cut["x"] < annotated["letters"][4]["box"][0]
    with Image.open(BytesIO(images["mask"])) as mask:
        assert len(runs((np.asarray(mask.crop(quick["box"])) < 128).any(axis=0))) == len("quick")
    assert following["text"] == "lunch"
    assert following["status"] == "proposed"
    assert all(item["word_id"] != quick["id"]
               for slot in extraction["glyphs"] for item in slot["candidates"])


def test_dot_between_two_plausible_stems_needs_review():
    ink = np.zeros((32, 20), dtype=bool)
    ink[9:31, 2:5] = True
    ink[2:5, 8:11] = True
    ink[9:31, 14:17] = True

    assert group_detached_strokes(ink, runs(ink.any(axis=0)), "ii") == []


def test_thin_join_proposes_a_cut_without_selecting_the_joined_crops():
    payload, annotated = quick_join_fixture()
    images, _ = prepare_page(payload)
    extraction = extract_page(images["mask"], PARAGRAPH)
    quick = next(word for word in extraction["words"] if word["text"] == "quick")

    assert quick["status"] == "review"
    cut = quick["proposed_cut"]
    assert cut["after_index"] == 3
    assert annotated["letters"][3]["box"][2] <= cut["x"] < annotated["letters"][4]["box"][0]
    assert cut["top"] <= annotated["letters"][3]["baseline"] - 4 < cut["bottom"]
    assert all(item["word_id"] != quick["id"]
               for slot in extraction["glyphs"] for item in slot["candidates"])
    assert any("cut between c and k in quick" in warning for warning in extraction["warnings"])


def test_broad_join_stays_in_review_without_a_cut():
    payload, _ = quick_join_fixture(bridge_width=12)
    images, _ = prepare_page(payload)
    extraction = extract_page(images["mask"], PARAGRAPH)
    quick = next(word for word in extraction["words"] if word["text"] == "quick")

    assert quick["status"] == "review"
    assert "proposed_cut" not in quick


def test_two_plausible_cut_locations_stay_in_review():
    mask = Image.new("L", (240, 150), 255)
    draw = ImageDraw.Draw(mask)
    for left in (30, 45, 60, 78):
        draw.rectangle((left, 45, left + 6, 74), fill=0)
    draw.line((36, 57, 60, 57), fill=0, width=2)
    extraction = extract_page(png(mask), "cat")

    word, = extraction["words"]
    assert word["status"] == "review"
    assert "proposed_cut" not in word


def damaged_x_fixture(words=("box",)):
    payload, annotations = sample_page()
    with Image.open(BytesIO(payload)) as page:
        draw = ImageDraw.Draw(page)
        for word in annotations:
            if word["text"] in words:
                letter = next(letter for letter in word["letters"] if letter["character"] == "x")
                left, top, right, _ = letter["box"]
                draw.rectangle((left, top + 6, right - 1, top + 7),
                               fill=page.getpixel((0, 0)))
        return png(page), annotations


def test_ranking_selects_intact_x_and_keeps_the_damaged_crop_for_review():
    payload, annotations = damaged_x_fixture()
    images, _ = prepare_page(payload)
    extraction = extract_page(images["mask"], PARAGRAPH)
    slot = next(slot for slot in extraction["glyphs"] if slot["character"] == "x")
    intact, damaged = slot["candidates"]

    assert extraction["words"][intact["word_id"]]["text"] == "extra"
    assert extraction["words"][damaged["word_id"]]["text"] == "box"
    assert slot["selected"] == intact["id"]
    assert slot["alternates"] == []
    assert "separate ink pieces" in damaged["review_reason"]
    assert "review_reason" not in intact
    word_id, offset = map(int, damaged["id"].split("-"))
    assert all(abs(actual - expected) < 5 for actual, expected in
               zip(damaged["box"], annotations[word_id]["letters"][offset]["box"], strict=True))
    assert any("Preferred x in extra" in warning for warning in extraction["warnings"])

    assets, _ = compile_font(images["mask"], extraction)
    for format in ("ttf", "woff2"):
        with TTFont(BytesIO(assets[format])) as font:
            assert font["glyf"][font.getBestCmap()[ord("x")]].numberOfContours == 1


def test_ranking_keeps_source_order_when_both_x_crops_have_broken_strokes():
    payload, _ = damaged_x_fixture(("box", "extra"))
    images, _ = prepare_page(payload)
    extraction = extract_page(images["mask"], PARAGRAPH)
    slot = next(slot for slot in extraction["glyphs"] if slot["character"] == "x")

    assert len(slot["candidates"]) == 2
    assert extraction["words"][slot["candidates"][0]["word_id"]]["text"] == "box"
    assert slot["selected"] == slot["candidates"][0]["id"]
    assert all("review_reason" not in item for item in slot["candidates"])


def test_ranking_promotes_the_connected_crop_that_supports_the_comparison():
    continuous = Image.new("L", (32, 32), 0)
    draw = ImageDraw.Draw(continuous)
    draw.line((1, 1, 30, 30), fill=255, width=3)
    draw.line((30, 1, 1, 30), fill=255, width=3)
    broken = np.array(continuous)
    broken[8:10, :] = 0
    different = np.zeros_like(broken)
    different[1:4, :] = different[-4:-1, :] = 255
    ink = np.hstack((broken, different, np.asarray(continuous))) > 0
    candidates = [{"id": name, "box": [left, 0, left + 32, 32]}
                  for name, left in (("broken", 0), ("different", 32), ("connected", 64))]

    ranked = select_glyph_candidates(ink, "x", candidates)["candidates"]
    assert [candidate["id"] for candidate in ranked] == ["connected", "different", "broken"]
    assert "review_reason" not in ranked[1]


def alternate_x_fixture():
    payload, annotations = sample_page()
    extra = next(word for word in annotations if word["text"] == "extra")
    left, top, right, bottom = extra["letters"][1]["box"]
    with Image.open(BytesIO(payload)) as page:
        draw = ImageDraw.Draw(page)
        draw.rectangle((left, top, right - 1, bottom - 1), fill=page.getpixel((0, 0)))
        crossing = (left + 6, bottom - 7)
        draw.line(((left + 1, top + 1), crossing, (right - 2, bottom - 2)),
                  fill="#182a40", width=3)
        draw.line(((right - 2, top + 2), crossing, (left + 1, bottom - 2)),
                  fill="#182a40", width=3)
        return png(page)


@pytest.mark.parametrize("distinct", [False, True])
def test_x_alternates_preserve_source_crops_and_default_selection(distinct):
    payload = alternate_x_fixture() if distinct else sample_page()[0]
    images, _ = prepare_page(payload)
    extraction = extract_page(images["mask"], PARAGRAPH)
    slot = next(slot for slot in extraction["glyphs"] if slot["character"] == "x")
    default, later = slot["candidates"]

    assert [extraction["words"][item["word_id"]]["text"] for item in (default, later)] == ["box", "extra"]
    assert slot["selected"] == default["id"]
    if distinct:
        assert slot["alternates"] == [later["id"]]
        assert "duplicate_of" not in later
    else:
        assert slot["alternates"] == []
        assert later["duplicate_of"] == default["id"]


def test_ranking_offers_at_most_two_alternates_and_groups_resized_copies():
    shapes = []
    for crossing in [(16, 16), (8, 8), (19, 24), (24, 12)]:
        shape = Image.new("L", (32, 32), 0)
        draw = ImageDraw.Draw(shape)
        draw.line(((1, 1), crossing, (30, 30)), fill=255, width=3)
        draw.line(((30, 1), crossing, (1, 30)), fill=255, width=3)
        shapes.append(shape)
    occurrences = [
        ("default", shapes[0]), ("resized-default", shapes[0].resize((64, 64), Image.Resampling.NEAREST)),
        ("high", shapes[1]), ("low", shapes[2]), ("right", shapes[3]),
        ("resized-high", shapes[1].resize((64, 64), Image.Resampling.NEAREST)),
    ]
    mask = Image.new("L", (64 * len(occurrences), 64), 0)
    candidates = []
    for index, (key, shape) in enumerate(occurrences):
        left = index * 64
        mask.paste(shape, (left, 0))
        candidates.append({"id": key, "box": [left, 0, left + shape.width, shape.height]})

    slot = select_glyph_candidates(np.asarray(mask) > 0, "x", candidates)
    assert slot["selected"] == "default"
    assert slot["alternates"] == ["high", "low"]
    assert [item["id"] for item in slot["candidates"]] == [item["id"] for item in candidates]
    assert {item["id"]: item["duplicate_of"] for item in slot["candidates"] if "duplicate_of" in item} == {
        "resized-default": "default", "resized-high": "high",
    }
