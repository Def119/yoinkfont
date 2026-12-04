from io import BytesIO
from string import ascii_lowercase, ascii_uppercase

import numpy as np
import pytest
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw

from yoinkfont.alignment import align_spans
from yoinkfont.compiler import compile_font, reference_extraction, trace_glyph
from yoinkfont.extract import extract_page, find_line_spans, merge_runs, place_glyph_baselines, runs
from yoinkfont.fixture import sample_page
from yoinkfont.preprocess import ImageIssue, png, prepare_page
from yoinkfont.prompts import PARAGRAPH, coverage, expected_text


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
