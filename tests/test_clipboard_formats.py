"""Unit tests for PNG, CF_DIBV5, and CF_DIB binary codecs."""

from __future__ import annotations

import struct

from PIL import Image

from clipslim_ai.clipboard_formats import (
    decode_dib_bytes,
    decode_dibv5_bytes,
    decode_png_bytes,
    encode_dib_bytes,
    encode_dibv5_bytes,
    encode_png_bytes,
    normalize_grabbed_image,
)


def _sample_rgba(size: tuple[int, int] = (5, 3)) -> Image.Image:
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    img.putpixel((0, 0), (255, 0, 0, 255))  # red
    img.putpixel((1, 0), (0, 255, 0, 128))  # semi-transparent green
    img.putpixel((2, 0), (0, 0, 255, 255))  # blue
    img.putpixel((3, 0), (20, 40, 60, 0))  # fully transparent
    img.putpixel((4, 2), (240, 180, 30, 255))
    return img


def test_png_roundtrip_preserves_rgba() -> None:
    src = _sample_rgba()
    payload = encode_png_bytes(src)
    assert payload.startswith(b"\x89PNG\r\n\x1a\n")
    dst = decode_png_bytes(payload)
    assert dst.mode == "RGBA"
    assert dst.size == src.size
    assert dst.tobytes() == src.tobytes()


def test_dibv5_roundtrip_preserves_bgra_and_alpha() -> None:
    src = _sample_rgba((7, 5))
    payload = encode_dibv5_bytes(src)
    header_size, width, height, planes, bit_count = struct.unpack_from("<IiiHH", payload, 0)
    assert header_size == 124
    assert (width, height) == (7, 5)
    assert planes == 1
    assert bit_count == 32
    assert len(payload) == 124 + 7 * 5 * 4

    dst = decode_dibv5_bytes(payload)
    assert dst.mode == "RGBA"
    assert dst.size == src.size
    assert dst.getpixel((0, 0)) == (255, 0, 0, 255)
    assert dst.getpixel((1, 0)) == (0, 255, 0, 128)
    assert dst.getpixel((2, 0)) == (0, 0, 255, 255)
    assert dst.getpixel((3, 0))[3] == 0
    assert dst.getpixel((4, 2)) == (240, 180, 30, 255)


def test_dib_roundtrip_handles_odd_width_and_alpha_compositing() -> None:
    src = _sample_rgba((5, 3))
    payload = encode_dib_bytes(src)
    assert not payload.startswith(b"BM")
    dst = decode_dib_bytes(payload)
    assert dst.size == src.size
    assert dst.getpixel((0, 0)) == (255, 0, 0, 255)
    assert dst.getpixel((2, 0)) == (0, 0, 255, 255)
    # Fully transparent pixel composites onto white background in legacy 24-bpp DIB.
    assert dst.getpixel((3, 0)) == (255, 255, 255, 255)
    # Semi-transparent green over white produces light green.
    r, g, b, a = dst.getpixel((1, 0))
    assert a == 255
    assert 120 <= r <= 135 and g == 255 and 120 <= b <= 135


def test_dibv5_bitfields_with_redundant_12_byte_masks() -> None:
    w, h = 4, 4
    # Bottom-up BGRA pixel (B=16, G=32, R=48, A=255)
    pixels = b"\x10\x20\x30\xff" * (w * h)
    masks3 = struct.pack("<III", 0x00FF0000, 0x0000FF00, 0x000000FF)
    hdr124 = struct.pack(
        "<IiiHHIIiiIIIIIII36sIIIIIII",
        124,
        w,
        h,
        1,
        32,
        3,  # BI_BITFIELDS
        len(pixels),
        3780,
        3780,
        0,
        0,
        0x00FF0000,
        0x0000FF00,
        0x000000FF,
        0,  # zero alpha mask (opaque)
        0x73524742,
        b"\x00" * 36,
        0,
        0,
        0,
        4,
        0,
        0,
        0,
    )
    decoded = decode_dibv5_bytes(hdr124 + masks3 + pixels)
    assert decoded.mode == "RGBA"
    assert decoded.size == (w, h)
    assert decoded.getpixel((0, 0)) == (48, 32, 16, 255)
    assert decoded.getpixel((0, h - 1)) == (48, 32, 16, 255)


def test_normalize_grabbed_image_converts_rgb_and_ignores_non_images() -> None:
    rgb = Image.new("RGB", (20, 10), (12, 34, 56))
    rgba = normalize_grabbed_image(rgb)
    assert rgba is not None
    assert rgba.mode == "RGBA"
    assert rgba.getpixel((0, 0)) == (12, 34, 56, 255)

    assert normalize_grabbed_image(["C:\\fake\\file.png"]) is None
    assert normalize_grabbed_image(None) is None
