"""
Corrected versions of a document image for OCR.

Variants are produced lazily, cheapest first, so a good scan costs one pass.
"""

import os
from typing import Iterator, Optional

# Refuse decompression bombs. Must be set before OpenCV is imported.
os.environ.setdefault("OPENCV_IO_MAX_IMAGE_PIXELS", str(40_000_000))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

TARGET_MIN = 1600
TARGET_MAX = 2600


def _png(image: np.ndarray) -> bytes:
    return cv2.imencode(".png", image)[1].tobytes()


def _resize(image: np.ndarray) -> np.ndarray:
    longest = max(image.shape)
    target = min(max(longest, TARGET_MIN), TARGET_MAX)
    if target == longest:
        return image
    method = cv2.INTER_CUBIC if target > longest else cv2.INTER_AREA
    scale = target / longest
    return cv2.resize(image, None, fx=scale, fy=scale, interpolation=method)


def _even_lighting(image: np.ndarray) -> np.ndarray:
    """Divide by the estimated background to remove shadows and boost contrast."""
    background = cv2.GaussianBlur(image, (0, 0), sigmaX=max(image.shape) / 40)
    flat = cv2.divide(image, background, scale=255)
    return cv2.normalize(flat, None, 0, 255, cv2.NORM_MINMAX)


def _rotate(image: np.ndarray, angle: float) -> np.ndarray:
    height, width = image.shape
    matrix = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1.0)
    cos, sin = abs(matrix[0, 0]), abs(matrix[0, 1])
    new_width = int(height * sin + width * cos)
    new_height = int(height * cos + width * sin)
    matrix[0, 2] += new_width / 2 - width / 2
    matrix[1, 2] += new_height / 2 - height / 2
    border = int(np.median(image))
    return cv2.warpAffine(image, matrix, (new_width, new_height), borderValue=border)


def _skew_angle(image: np.ndarray) -> float:
    """Angle at which rows of text give the sharpest horizontal profile."""
    scale = 600 / max(image.shape)
    small = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    ink = cv2.adaptiveThreshold(
        small, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 25, 15
    )
    height, width = ink.shape

    def sharpness(angle: float) -> float:
        matrix = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1.0)
        turned = cv2.warpAffine(ink, matrix, (width, height))
        rows = turned.sum(axis=1, dtype=np.float64)
        return float(np.square(np.diff(rows)).sum())

    return max(range(-20, 21), key=sharpness)


def _order(points: np.ndarray) -> np.ndarray:
    """Top left, top right, bottom right, bottom left."""
    total = points.sum(axis=1)
    difference = np.diff(points, axis=1).ravel()
    return np.float32(
        [
            points[total.argmin()],
            points[difference.argmin()],
            points[total.argmax()],
            points[difference.argmax()],
        ]
    )


def _find_card(image: np.ndarray) -> Optional[np.ndarray]:
    """Crop and flatten a light card photographed on a darker surface."""
    blurred = cv2.GaussianBlur(image, (7, 7), 0)
    _, mask = cv2.threshold(blurred, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    largest = max(contours, key=cv2.contourArea)
    share = cv2.contourArea(largest) / image.size
    if not 0.15 <= share <= 0.95:
        return None
    outline = cv2.approxPolyDP(largest, 0.02 * cv2.arcLength(largest, True), True)
    if len(outline) != 4:
        return None
    corners = _order(outline.reshape(4, 2).astype(np.float32))
    top_left, top_right, bottom_right, bottom_left = corners
    width = int(
        max(
            np.linalg.norm(top_right - top_left),
            np.linalg.norm(bottom_right - bottom_left),
        )
    )
    height = int(
        max(
            np.linalg.norm(bottom_left - top_left),
            np.linalg.norm(bottom_right - top_right),
        )
    )
    if width < 100 or height < 100:
        return None
    flat = np.float32([[0, 0], [width, 0], [width, height], [0, height]])
    matrix = cv2.getPerspectiveTransform(corners, flat)
    return cv2.warpPerspective(image, matrix, (width, height))


def variants(content: bytes) -> Iterator[bytes]:
    """Yield the original image, then progressively corrected versions of it."""
    yield content
    image = cv2.imdecode(np.frombuffer(content, np.uint8), cv2.IMREAD_GRAYSCALE)
    if image is None:
        return
    image = _resize(image)
    flat = _even_lighting(image)
    yield _png(flat)

    angle = _skew_angle(flat)
    if angle:
        yield _png(_rotate(flat, angle))

    card = _find_card(image)
    if card is not None:
        card = _even_lighting(_resize(card))
        yield _png(card)
        card_angle = _skew_angle(card)
        if card_angle:
            yield _png(_rotate(card, card_angle))

    for turn in (cv2.ROTATE_180, cv2.ROTATE_90_CLOCKWISE):
        yield _png(cv2.rotate(flat, turn))
    yield _png(cv2.rotate(flat, cv2.ROTATE_90_COUNTERCLOCKWISE))
    yield _png(cv2.medianBlur(flat, 5))
