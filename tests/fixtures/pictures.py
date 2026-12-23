"""Small pictures that open, for the tests that upload one through the API (invented, one colour)."""
import io

from PIL import Image


def picture(width: int = 8, height: int = 8, kind: str = "PNG", mode: str = "RGB") -> bytes:
    out = io.BytesIO()
    Image.new(mode, (width, height), 1).save(out, kind)
    return out.getvalue()
