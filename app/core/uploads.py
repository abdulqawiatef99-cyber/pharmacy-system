"""A picture or a PDF somebody uploads, looked at before it is kept: does it open, and can this PC draw it?

Which types a screen takes is that screen's own list. A picture says its width and height in its first bytes, and a
small file can say a huge one: only those bytes are read here, nothing is drawn. A file cut off on its way opens nowhere,
so it is refused while the person who has it is still at the counter.
"""
from __future__ import annotations

import io

from PIL import Image

from .errors import ValidationFailed
from .messages import msg

MAX_PIXELS = 65_000_000            # a phone of 64 megapixels; on the screen that is 260 MB of the PC's memory


def _picture_format(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG"):
        return "PNG"
    if data.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    return "WEBP" if data[:4] == b"RIFF" and data[8:12] == b"WEBP" else None


def check(data: bytes) -> None:
    """Refuses, in words, a picture or a PDF that does not open and a picture too big to draw. Any other file passes."""
    kind = _picture_format(data)
    if kind:
        try:
            with Image.open(io.BytesIO(data), formats=(kind,)) as picture:
                pixels = picture.width * picture.height
        except Image.DecompressionBombError:
            pixels = MAX_PIXELS + 1
        except Exception:                      # whatever the reader says of it, the file is the person's and not a fault here
            raise ValidationFailed(msg("upload.picture_unreadable"), code="file_unreadable") from None
        if pixels > MAX_PIXELS:
            raise ValidationFailed(msg("upload.picture_dimensions"), code="picture_dimensions")
    elif data.startswith(b"%PDF") and (b" obj" not in data or b"startxref" not in data and b"%%EOF" not in data):
        raise ValidationFailed(msg("upload.pdf_unreadable"), code="file_unreadable")
