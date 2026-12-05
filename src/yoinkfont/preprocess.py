from io import BytesIO
from math import ceil, radians, tan
from time import perf_counter

import numpy as np
from PIL import Image, ImageFilter, ImageOps, UnidentifiedImageError

from .perspective import rectify_page


MAX_BYTES = 12 * 1024 * 1024
MAX_PIXELS = 25_000_000
MAX_LONG_EDGE = 2200
BACKGROUND_FILTER = 15
LOCAL_BLUR_RADIUS = 9
INK_LIGHTNESS_LIMIT = 220
MIN_LOCAL_CONTRAST = 12
MIN_INK_FRACTION = .0006
MAX_INK_FRACTION = .40


class ImageIssue(ValueError):
    """Explain an image failure in terms of how the user can retake it."""


def png(image: Image.Image) -> bytes:
    output = BytesIO()
    clean = image.copy()
    clean.info.clear()
    clean.save(output, "PNG")
    return output.getvalue()


def ink_mask(normalized: Image.Image, min_local_contrast: int = MIN_LOCAL_CONTRAST, *,
             lightness_limit: int = INK_LIGHTNESS_LIMIT, local_blur_radius: int = LOCAL_BLUR_RADIUS) -> np.ndarray:
    contrast = np.asarray(normalized, dtype=np.int16)
    local = np.asarray(normalized.filter(ImageFilter.BoxBlur(local_blur_radius)), dtype=np.int16)
    return (contrast < lightness_limit) & ((local - contrast) >= min_local_contrast)


def remask_page(normalized_png: bytes, min_local_contrast: int, parameters: dict) -> tuple[bytes, dict]:
    settings = {**parameters, "min_local_contrast": min_local_contrast}
    settings.setdefault("ink_lightness_limit", INK_LIGHTNESS_LIMIT)
    settings.setdefault("local_blur_radius_px", LOCAL_BLUR_RADIUS)
    started = perf_counter()
    with Image.open(BytesIO(normalized_png)) as image:
        normalized = image.convert("L")
    decoded = perf_counter()
    ink = ink_mask(normalized, min_local_contrast, lightness_limit=settings["ink_lightness_limit"],
                   local_blur_radius=settings["local_blur_radius_px"])
    fraction = round(float(ink.mean()), 4)
    mask = Image.fromarray(np.where(ink, 0, 255).astype(np.uint8))
    masked = perf_counter()
    encoded = png(mask)
    return encoded, {
        "ink_fraction": fraction,
        "preprocessing_parameters": settings,
        "timings_ms": {
            "read_normalized": round((decoded - started) * 1000, 1),
            "ink_mask": round((masked - decoded) * 1000, 1),
            "encode_mask": round((perf_counter() - masked) * 1000, 1),
        },
    }


def estimate_deskew(mask: Image.Image) -> float:
    sample = mask.copy()
    sample.thumbnail((740, 740), Image.Resampling.BOX)
    darkness = 255 - np.asarray(sample)
    height, width = darkness.shape
    # Page edges can dominate projection scores when the sheet fills the frame.
    margin = round(width * .06)
    interior = darkness[:, margin:width - margin]
    y, x = np.nonzero(interior)
    weights = interior[y, x]
    centered_x = x - (interior.shape[1] - 1) / 2
    padding = ceil(width * .05)

    def score(angle: float) -> float:
        projected = np.rint(y - centered_x * tan(radians(angle)) + padding).astype(int)
        rows = np.bincount(projected, weights=weights, minlength=height + 2 * padding)
        smooth = np.convolve(rows, [.25, .5, .25], mode="same")
        return float(np.dot(smooth, smooth))

    angles = [step * .25 for step in range(-20, 21)]
    angle = max(angles, key=score)
    if not .5 <= abs(angle) < 5 or score(angle) < 1.05 * score(0):
        return 0.0
    return angle


def prepare_page(payload: bytes) -> tuple[dict[str, bytes], dict]:
    started = perf_counter()
    try:
        with Image.open(BytesIO(payload), formats=["JPEG", "PNG", "WEBP"]) as upload:
            if upload.width * upload.height > MAX_PIXELS:
                raise ImageIssue("Use a photo with fewer than 25 million pixels.")
            original = ImageOps.exif_transpose(upload).convert("RGB")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ImageIssue("Upload a readable JPEG, PNG, or WebP photo.") from exc
    original.thumbnail((MAX_LONG_EDGE, MAX_LONG_EDGE), Image.Resampling.LANCZOS)
    if min(original.size) < 100:
        raise ImageIssue("Move closer and take a larger photo of the full paragraph.")
    decoded = perf_counter()
    original, perspective_corrected = rectify_page(original)
    rectified = perf_counter()
    gray = ImageOps.grayscale(original)
    radius = max(5, min(gray.size) / 48)
    background = np.asarray(gray.filter(ImageFilter.MaxFilter(BACKGROUND_FILTER)).filter(
        ImageFilter.GaussianBlur(radius)), dtype=np.float32)
    raw = np.asarray(gray, dtype=np.float32)
    normalized = Image.fromarray(np.clip(255 * raw / np.maximum(background, 1), 0, 255)
                                 .astype(np.uint8))
    normalized_at = perf_counter()
    ink = ink_mask(normalized)
    fraction = float(ink.mean())
    if fraction < MIN_INK_FRACTION or fraction > MAX_INK_FRACTION:
        raise ImageIssue("The page has too little readable ink. Use dark ink and even lighting.")
    mask = Image.fromarray(np.where(ink, 0, 255).astype(np.uint8))
    masked = perf_counter()
    angle = estimate_deskew(mask)
    if angle:
        original = original.rotate(angle, Image.Resampling.BICUBIC, fillcolor="white")
        normalized = normalized.rotate(angle, Image.Resampling.BICUBIC, fillcolor=255)
        ink = ink_mask(normalized)
        mask = Image.fromarray(np.where(ink, 0, 255).astype(np.uint8))
        fraction = float(ink.mean())
    deskewed = perf_counter()
    assets = {"original": png(original), "normalized": png(normalized), "mask": png(mask)}
    encoded = perf_counter()
    return (
        assets,
        {
            "width": original.width,
            "height": original.height,
            "ink_fraction": round(fraction, 4),
            "deskew_angle_deg": angle,
            "perspective_corrected": perspective_corrected,
            "preprocessing_parameters": {
                "max_long_edge_px": MAX_LONG_EDGE,
                "background_filter_px": BACKGROUND_FILTER,
                "background_blur_radius_px": radius,
                "local_blur_radius_px": LOCAL_BLUR_RADIUS,
                "ink_lightness_limit": INK_LIGHTNESS_LIMIT,
                "min_local_contrast": MIN_LOCAL_CONTRAST,
                "ink_fraction_limits": [MIN_INK_FRACTION, MAX_INK_FRACTION],
            },
            "timings_ms": {
                "orientation": round((decoded - started) * 1000, 1),
                "perspective": round((rectified - decoded) * 1000, 1),
                "lighting": round((normalized_at - rectified) * 1000, 1),
                "ink_mask": round((masked - normalized_at) * 1000, 1),
                "deskew": round((deskewed - masked) * 1000, 1),
                "encode": round((encoded - deskewed) * 1000, 1),
            },
        },
    )
