"""A generated print fixture with known character positions for regression tests."""

from io import BytesIO
from typing import Literal

from PIL import Image, ImageChops, ImageDraw, ImageFont

from .prompts import expected_text


SampleFixture = Literal["print", "faint-dot"]
SAMPLE_UPLOAD_NAMES: dict[str, SampleFixture] = {
    "generated-sample.png": "print",
    "generated-faint-dot.png": "faint-dot",
}


def fade_i_dot(page: Image.Image, letter: dict, paper: str) -> None:
    left, top, right, _ = letter["box"]
    crop = page.crop(letter["box"])
    background = Image.new("RGB", crop.size, paper)
    ink = ImageChops.difference(crop, background)
    dot_height = next(row for row in range(1, crop.height)
                      if ink.crop((0, row, crop.width, row + 1)).getbbox() is None)
    dot = (left, top, right, top + dot_height)
    original = page.crop(dot)
    faded = Image.blend(Image.new("RGB", original.size, paper), original, .22)
    page.paste(faded, dot[:2])
    letter["dot_box"] = dot


def sample_page(footers: list[str] | None = None, *, fixture: SampleFixture = "print") -> tuple[bytes, list[dict]]:
    font = ImageFont.load_default(size=39)
    lines = []
    for paragraph in expected_text(footers or []).splitlines():
        words = paragraph.split()
        lines.extend(words[i:i+9] for i in range(0, len(words), 9))
    paper = "#faf7ee"
    page = Image.new("RGB", (1390, 75 + 64 * len(lines)), paper)
    draw = ImageDraw.Draw(page)
    annotations = []
    for line_number, words in enumerate(lines):
        baseline = 62 + line_number * 64
        x = 36
        for word in words:
            letters = []
            for char in word:
                box = draw.textbbox((x, baseline), char, font=font, anchor="ls")
                draw.text((x, baseline), char, font=font, fill="#182a40", anchor="ls")
                crop = page.crop(box)
                bounds = ImageChops.difference(crop, Image.new("RGB", crop.size, paper)).getbbox()
                left, top, right, bottom = bounds
                letters.append({"character": char,
                                "box": (box[0] + left, box[1] + top,
                                        box[0] + right, box[1] + bottom),
                                "baseline": baseline})
                x += round(font.getlength(char)) + 4
            annotations.append({"text": word, "letters": letters})
            x += 23
    if fixture == "faint-dot":
        quick = next(word for word in annotations if word["text"] == "quick")
        fade_i_dot(page, quick["letters"][2], paper)
    output = BytesIO()
    page.save(output, "PNG")
    return output.getvalue(), annotations
