from io import BytesIO
from time import perf_counter

import numpy as np
from PIL import Image, ImageFilter, ImageOps, UnidentifiedImageError


MAX_BYTES = 12 * 1024 * 1024
MAX_PIXELS = 25_000_000


class ImageIssue(ValueError):
    """Explain an image failure in terms of how the user can retake it."""


def png(image: Image.Image) -> bytes:
    output = BytesIO()
    clean = image.copy()
    clean.info.clear()
    clean.save(output, "PNG")
    return output.getvalue()


def prepare_page(payload: bytes) -> tuple[dict[str, bytes], dict]:
    started = perf_counter()
    try:
        with Image.open(BytesIO(payload), formats=["JPEG", "PNG", "WEBP"]) as upload:
            if upload.width * upload.height > MAX_PIXELS:
                raise ImageIssue("Use a photo with fewer than 25 million pixels.")
            original = ImageOps.exif_transpose(upload).convert("RGB")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ImageIssue("Upload a readable JPEG, PNG, or WebP photo.") from exc
    original.thumbnail((2200, 2200), Image.Resampling.LANCZOS)
    if min(original.size) < 100:
        raise ImageIssue("Move closer and take a larger photo of the full paragraph.")
    decoded = perf_counter()
    gray = ImageOps.grayscale(original)
    radius = max(5, min(gray.size) / 48)
    background = np.asarray(gray.filter(ImageFilter.MaxFilter(15)).filter(
        ImageFilter.GaussianBlur(radius)), dtype=np.float32)
    raw = np.asarray(gray, dtype=np.float32)
    normalized = Image.fromarray(np.clip(255 * raw / np.maximum(background, 1), 0, 255)
                                 .astype(np.uint8))
    normalized_at = perf_counter()
    contrast = np.asarray(normalized, dtype=np.int16)
    local = np.asarray(normalized.filter(ImageFilter.BoxBlur(9)), dtype=np.int16)
    ink = (contrast < 220) & ((local - contrast) >= 12)
    fraction = float(ink.mean())
    if fraction < 0.0006 or fraction > 0.40:
        raise ImageIssue("The page has too little readable ink. Use dark ink and even lighting.")
    mask = Image.fromarray(np.where(ink, 0, 255).astype(np.uint8))
    masked = perf_counter()
    return (
        {"original": png(original), "normalized": png(normalized), "mask": png(mask)},
        {
            "width": original.width,
            "height": original.height,
            "ink_fraction": round(fraction, 4),
            "timings_ms": {
                "orientation": round((decoded - started) * 1000, 1),
                "lighting": round((normalized_at - decoded) * 1000, 1),
                "ink_mask": round((masked - normalized_at) * 1000, 1),
            },
        },
    )
