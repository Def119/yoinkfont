from io import BytesIO
from typing import Annotated

from PIL import Image, ImageDraw, ImageOps, UnidentifiedImageError
from pydantic import Field, StrictInt, TypeAdapter

from .compiler import font_scale, page_candidates, read_crops, selected_crops, trace_glyph


IMAGE_BYTES = 4 * 1024 * 1024
DRAWING_BYTES = 65536
DRAWING_SIZE = (384, 240)
DRAWING_BASELINE = 173
X = Annotated[StrictInt, Field(ge=0, lt=DRAWING_SIZE[0])]
Y = Annotated[StrictInt, Field(ge=0, lt=DRAWING_SIZE[1])]
Stroke = Annotated[list[tuple[X, Y]], Field(min_length=1, max_length=4096)]
strokes_type = TypeAdapter(Annotated[list[Stroke], Field(min_length=1, max_length=64)])


def image_ink(payload: bytes) -> Image.Image:
    try:
        with Image.open(BytesIO(payload), formats=("JPEG", "PNG", "WEBP")) as image:
            if image.width * image.height > 8_000_000:
                raise ValueError("Use a cropped letter image under 8 million pixels.")
            rgba = ImageOps.exif_transpose(image).convert("RGBA")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("Upload a readable JPEG, PNG, or WebP image.") from exc
    background = Image.new("RGBA", rgba.size, "white")
    gray = Image.alpha_composite(background, rgba).convert("L")
    gray.thumbnail((640, 640), Image.Resampling.LANCZOS)
    darkest, lightest = gray.getextrema()
    if lightest - darkest < 24:
        raise ValueError("Use dark ink on a light background.")
    histogram = gray.histogram()
    total = gray.width * gray.height
    weighted = sum(level * count for level, count in enumerate(histogram))
    threshold, best, count, dark = 0, -1, 0, 0
    # Otsu threshold separates dark ink and paper for a cropped single-letter photo.
    for level, pixels in enumerate(histogram):
        count += pixels
        dark += level * pixels
        if not 0 < count < total:
            continue
        score = (dark * total - weighted * count) ** 2 / (count * (total - count))
        if score > best:
            threshold, best = level, score
    return gray.point(lambda pixel: 0 if pixel <= min(threshold, 220) else 255)


def drawing_ink(payload: str) -> Image.Image:
    try:
        strokes = strokes_type.validate_json(payload)
    except ValueError as exc:
        raise ValueError("Send strokes with points inside the drawing area.") from exc
    if sum(len(stroke) for stroke in strokes) > 4096:
        raise ValueError("Use up to 4,096 points in a drawing.")
    scale, radius = 2, 7
    ink = Image.new("L", tuple(edge * scale for edge in DRAWING_SIZE), "white")
    draw = ImageDraw.Draw(ink)
    for stroke in strokes:
        points = [(x * scale, y * scale) for x, y in stroke]
        if len(points) > 1:
            draw.line(points, fill=0, width=2 * radius)
        for x, y in points:
            draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=0)
    return ink


def replacement_vector(ink: Image.Image, source: str, mask: bytes, review: dict, character: str) -> str:
    box = ImageOps.invert(ink).getbbox()
    if box is None or ink.histogram()[0] < 4:
        raise ValueError("Include visible ink for the letter.")
    crop = ink.crop(box)
    if source == "drawing":
        # Use the drawing guide for the vertical position and the page x-height for scale.
        scale, baseline = 2.5, DRAWING_BASELINE * 2 - box[1]
    else:
        candidates = page_candidates(review, selected_crops(review))
        crops = read_crops(mask, candidates)
        if character in crops:
            original, original_baseline = crops[character]
            height = original.height * font_scale(crops)
            fraction = original_baseline / original.height
        elif character in ".,:'\"":
            height, fraction = (190, 0.5) if character == "," else (130, 1)
        elif character in "gjpqyQ":
            height, fraction = 700, 5 / 7
        else:
            height, fraction = (730 if character.isupper() or character in "bdfhklit0123456789" else 500), 1
        scale, baseline = height / crop.height, round(fraction * crop.height)
    if max(crop.width, crop.height) * scale > 3000 or abs(baseline * scale) > 3000:
        raise ValueError("Use a tighter crop around one letter.")
    glyph = trace_glyph(crop, scale, baseline)
    if glyph.numberOfContours == 0 or len(glyph.coordinates) > 4096:
        raise ValueError("Use a clear, simple image or drawing of one letter.")
    glyph.recalcBounds(None)
    return glyph.compile(None).hex()
