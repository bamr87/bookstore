"""Barcode images: read the EAN-13 (the ISBN) off a photo of a book's back cover.

Needs the ``scan`` extra (``pip install 'bookstore[scan]'``: zxing-cpp and Pillow). A USB or
Bluetooth barcode scanner needs nothing: it types the digits, and ``bookstore scan`` reads them.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

from .. import isbn as isbnlib

MAX_IMAGE_BYTES = 15 * 1024 * 1024


class ScanDependencyError(RuntimeError):
    pass


def _modules() -> tuple[Any, Any]:
    try:
        import zxingcpp
        from PIL import Image, ImageOps
    except ImportError as exc:  # pragma: no cover - exercised only without the extra
        raise ScanDependencyError("reading barcode images needs the scan extra: pip install 'bookstore[scan]'") from exc
    return zxingcpp, (Image, ImageOps)


def read_isbns(source: str | Path | bytes) -> list[str]:
    """Every ISBN barcode in an image (path or bytes), as ISBN-13, in reading order, without duplicates."""
    zxingcpp, (Image, ImageOps) = _modules()
    if isinstance(source, bytes):
        if len(source) > MAX_IMAGE_BYTES:
            raise ValueError("image is larger than 15 MB")
        image = Image.open(io.BytesIO(source))
    else:
        image = Image.open(source)
    image = ImageOps.exif_transpose(image).convert("L")
    found: list[str] = []
    for result in zxingcpp.read_barcodes(image):
        isbn = isbnlib.from_barcode(result.text)
        if isbn and isbn not in found:
            found.append(isbn)
    return found
