from itertools import combinations

import numpy as np
from PIL import Image, ImageFilter, ImageOps


def fit_page_edge(rows: np.ndarray) -> tuple[float, float] | None:
    """Find a consistent dark-to-light transition when scanning inward."""
    height, width = rows.shape
    scan_rows = np.unique(np.rint(np.linspace(.24 * height, .76 * height, 19)).astype(int))
    span = max(3, round(width * .012))
    start = max(span, round(width * .015))
    stop = round(width * .43)
    if stop <= start:
        return None

    positions = np.arange(start, stop)
    scans = rows[scan_rows].astype(np.float64)
    sums = np.pad(scans.cumsum(axis=1), ((0, 0), (1, 0)))
    contrast = (sums[:, positions + span] + sums[:, positions - span]
                - 2 * sums[:, positions]) / span
    best_indices = contrast.argmax(axis=1)
    strong = contrast[np.arange(len(scans)), best_indices] >= 18
    y = scan_rows[strong].astype(float)
    x = positions[best_indices[strong]].astype(float)
    minimum = (2 * len(scan_rows) + 2) // 3
    if len(x) < minimum:
        return None

    tolerance = max(2.0, width * .006)
    best = np.zeros(len(x), dtype=bool)
    for a, b in combinations(range(len(x)), 2):
        slope = (x[b] - x[a]) / (y[b] - y[a])
        inliers = np.abs(x - (x[a] + slope * (y - y[a]))) <= tolerance
        if inliers.sum() > best.sum():
            best = inliers
    if best.sum() < minimum or np.ptp(y[best]) < height * .32:
        return None
    slope, intercept = np.polyfit(y[best], x[best], 1)
    return float(slope), float(intercept)


def page_corners(image: Image.Image) -> np.ndarray | None:
    """Return a supported trapezoid for a light page on a darker surface."""
    sample = ImageOps.grayscale(image)
    sample.thumbnail((480, 480), Image.Resampling.BOX)
    rows = np.asarray(sample.filter(ImageFilter.GaussianBlur(.8)))
    height, width = rows.shape
    if min(width, height) < 65:
        return None
    top = fit_page_edge(rows.T)
    bottom = fit_page_edge(rows[::-1].T)
    left = fit_page_edge(rows)
    right = fit_page_edge(rows[:, ::-1])
    if top is None or bottom is None or left is None or right is None:
        return None

    def intersection(horizontal, vertical, invert_y=False, invert_x=False):
        sy, ty = horizontal
        sx, tx = vertical
        if invert_y:
            sy, ty = -sy, height - 1 - ty
        if invert_x:
            sx, tx = -sx, width - 1 - tx
        divisor = 1 - sx * sy
        if abs(divisor) < .5:
            return None
        x = (sx * ty + tx) / divisor
        return x, sy * x + ty

    points = [intersection(top, left), intersection(top, right, invert_x=True),
              intersection(bottom, right, invert_y=True, invert_x=True),
              intersection(bottom, left, invert_y=True)]
    if any(point is None for point in points):
        return None
    corners = np.asarray(points)
    # Reject borders inferred outside the capture and quads with the wrong order.
    if (np.any(corners < 1) or np.any(corners > [width - 2, height - 2])
            or np.any(corners[[0, 3], 0] >= width / 2)
            or np.any(corners[[1, 2], 0] <= width / 2)
            or np.any(corners[[0, 1], 1] >= height / 2)
            or np.any(corners[[2, 3], 1] <= height / 2)):
        return None
    sides = np.roll(corners, -1, axis=0) - corners
    next_sides = np.roll(sides, -1, axis=0)
    if np.any(sides[:, 0] * next_sides[:, 1] - sides[:, 1] * next_sides[:, 0] <= 0):
        return None
    lengths = np.linalg.norm(sides, axis=1)
    if np.any(lengths < [.42 * width, .42 * height, .42 * width, .42 * height]):
        return None
    convergence = np.abs(lengths[:2] - lengths[2:]) / np.maximum(lengths[:2], lengths[2:])
    if convergence.max() < .06 or convergence.max() > .42:
        return None
    return corners * [image.width / width, image.height / height]


def rectify_page(image: Image.Image) -> tuple[Image.Image, bool]:
    corners = page_corners(image)
    if corners is None:
        return image, False

    # Inset the samples slightly to discard the edge and its resampling halo.
    corners = corners * .98 + corners.mean(axis=0) * .02
    lengths = np.linalg.norm(np.roll(corners, -1, axis=0) - corners, axis=1)
    # Sample at the more detailed edge in each direction. Averaging the
    # foreshortened edge here would compress the spacing on tapered pages.
    width = round(max(lengths[0], lengths[2]))
    height = round(max(lengths[1], lengths[3]))
    target = [(0, 0), (width, 0), (width, height), (0, height)]
    matrix, coordinates = [], []
    for (x, y), (u, v) in zip(target, corners):
        matrix.extend(([x, y, 1, 0, 0, 0, -x * u, -y * u],
                       [0, 0, 0, x, y, 1, -x * v, -y * v]))
        coordinates.extend((u, v))
    coefficients = np.linalg.solve(matrix, coordinates)
    corrected = image.transform((width, height), Image.Transform.PERSPECTIVE, coefficients,
                                Image.Resampling.BICUBIC)
    return corrected, True
