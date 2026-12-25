"""PNG, CF_DIBV5, and CF_DIB codecs plus a safe Windows clipboard backend."""

from __future__ import annotations

import io
import struct
import sys
import time
from collections.abc import Callable
from typing import Protocol

from PIL import Image

from clipslim_ai.image_resize import ensure_rgba, has_effective_transparency

# Standard Windows clipboard format identifiers.
CF_BITMAP = 2
CF_DIB = 8
CF_DIBV5 = 17

# DIB compression & header constants.
_BI_RGB = 0
_BI_BITFIELDS = 3
_LCS_SRGB = 0x73524742  # 'sRGB'
_LCS_GM_IMAGES = 4
_PIXELS_PER_METER_96DPI = 3780
_GMEM_MOVEABLE = 0x0002

_BITMAPV5HEADER_FMT = "<IiiHHIIiiIIIIIII36sIIIIIII"
_BITMAPV5HEADER_SIZE = struct.calcsize(_BITMAPV5HEADER_FMT)
assert _BITMAPV5HEADER_SIZE == 124


class ClipboardError(RuntimeError):
    """Raised when reading or writing the clipboard fails."""


class StaleClipboardError(ClipboardError):
    """Raised when the clipboard sequence changed before an atomic write."""


class ClipboardBackend(Protocol):
    """Minimal clipboard abstraction used by the app and tests."""

    def get_sequence_number(self) -> int: ...

    def read_image(self) -> tuple[int, Image.Image | None]: ...

    def write_image(
        self,
        image: Image.Image,
        expected_sequence: int | None = None,
    ) -> int: ...


def encode_png_bytes(image: Image.Image) -> bytes:
    """Encode an image as lossless RGBA PNG bytes."""
    rgba, _ = ensure_rgba(image)
    buf = io.BytesIO()
    rgba.save(buf, format="PNG")
    return buf.getvalue()


def decode_png_bytes(data: bytes) -> Image.Image:
    """Decode PNG bytes into a normalized RGBA image."""
    with Image.open(io.BytesIO(data)) as img:
        img.load()
        rgba, _ = ensure_rgba(img)
        return rgba


def encode_dibv5_bytes(image: Image.Image) -> bytes:
    """Encode an image as a 32-bpp bottom-up ``CF_DIBV5`` (BGRA) payload."""
    rgba, _ = ensure_rgba(image)
    width, height = rgba.size
    flipped = rgba.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    pixel_data = flipped.tobytes("raw", "BGRA")
    header = struct.pack(
        _BITMAPV5HEADER_FMT,
        _BITMAPV5HEADER_SIZE,
        width,
        height,
        1,  # bV5Planes
        32,  # bV5BitCount
        _BI_RGB,  # bV5Compression
        len(pixel_data),  # bV5SizeImage
        _PIXELS_PER_METER_96DPI,
        _PIXELS_PER_METER_96DPI,
        0,  # bV5ClrUsed
        0,  # bV5ClrImportant
        0x00FF0000,  # bV5RedMask
        0x0000FF00,  # bV5GreenMask
        0x000000FF,  # bV5BlueMask
        0xFF000000,  # bV5AlphaMask
        _LCS_SRGB,  # bV5CSType
        b"\x00" * 36,  # bV5Endpoints
        0,  # bV5GammaRed
        0,  # bV5GammaGreen
        0,  # bV5GammaBlue
        _LCS_GM_IMAGES,  # bV5Intent
        0,  # bV5ProfileData
        0,  # bV5ProfileSize
        0,  # bV5Reserved
    )
    return header + pixel_data


def _mask_shift(mask: int) -> int:
    if mask == 0:
        return 0
    return (mask & -mask).bit_length() - 1


def _extract_channel(pixel: int, mask: int) -> int:
    if mask == 0:
        return 0
    shift = _mask_shift(mask)
    max_val = mask >> shift
    val = (pixel & mask) >> shift
    if max_val == 255:
        return val
    return round(val * 255 / max_val)


def decode_dibv5_bytes(data: bytes) -> Image.Image:
    """Decode ``CF_DIBV5`` (or 32-bpp DIB/V4/V5) bytes into an RGBA image."""
    if len(data) < 40:
        raise ValueError(f"DIBV5 payload too short: {len(data)} bytes")

    header_size, width, raw_height, _planes, bit_count, compression = struct.unpack_from(
        "<IiiHHI", data, 0
    )
    if header_size < 40 or header_size > len(data):
        raise ValueError(f"Invalid DIB header size: {header_size}")
    if width <= 0 or raw_height == 0:
        raise ValueError(f"Invalid DIB dimensions: {width}x{raw_height}")

    # Fall back to the BMP wrapper decoder for non-32-bpp payloads.
    if bit_count != 32:
        return decode_dib_bytes(data)

    height = abs(raw_height)
    top_down = raw_height < 0

    pixel_offset = header_size
    r_mask, g_mask, b_mask, a_mask = 0x00FF0000, 0x0000FF00, 0x000000FF, 0xFF000000
    if header_size >= 56 and len(data) >= 56:
        r_mask, g_mask, b_mask, a_mask = struct.unpack_from("<IIII", data, 40)
        if compression == _BI_BITFIELDS:
            if header_size == 40:
                pixel_offset += 12
            elif (
                len(data) >= header_size + 12 + width * height * 4
                and struct.unpack_from("<III", data, header_size) == (r_mask, g_mask, b_mask)
            ):
                # Some Windows GDI producers append redundant 12-byte BI_BITFIELDS masks
                # even when the header is already a 124-byte BITMAPV5HEADER.
                pixel_offset += 12
    elif compression == _BI_BITFIELDS:
        if len(data) < header_size + 12:
            raise ValueError("Missing BI_BITFIELDS masks in DIBV5 payload")
        r_mask, g_mask, b_mask = struct.unpack_from("<III", data, header_size)
        a_mask = 0
        pixel_offset += 12

    expected_size = width * height * 4
    pixel_data = data[pixel_offset : pixel_offset + expected_size]
    if len(pixel_data) < expected_size:
        raise ValueError(
            f"Truncated DIBV5 pixel data: expected {expected_size}, got {len(pixel_data)}"
        )

    default_masks = (r_mask, g_mask, b_mask, a_mask) == (
        0x00FF0000,
        0x0000FF00,
        0x000000FF,
        0xFF000000,
    )
    if default_masks or (r_mask, g_mask, b_mask, a_mask) == (
        0x00FF0000,
        0x0000FF00,
        0x000000FF,
        0,
    ):
        rgba = Image.frombytes("RGBA", (width, height), pixel_data, "raw", "BGRA")
        if not top_down:
            rgba = rgba.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        if a_mask == 0 or (header_size < 108 and rgba.getchannel("A").getextrema()[1] == 0):
            rgba.putalpha(255)
        return rgba

    # General bitfield fallback for non-standard 32-bpp masks.
    out = bytearray(expected_size)
    has_non_zero_alpha = False
    for idx in range(width * height):
        pixel = struct.unpack_from("<I", pixel_data, idx * 4)[0]
        r = _extract_channel(pixel, r_mask)
        g = _extract_channel(pixel, g_mask)
        b = _extract_channel(pixel, b_mask)
        a = _extract_channel(pixel, a_mask) if a_mask else 255
        if a:
            has_non_zero_alpha = True
        base = idx * 4
        out[base] = r
        out[base + 1] = g
        out[base + 2] = b
        out[base + 3] = a
    rgba = Image.frombytes("RGBA", (width, height), bytes(out))
    if not top_down:
        rgba = rgba.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    if not has_non_zero_alpha and header_size < 108:
        rgba.putalpha(255)
    return rgba


def encode_dib_bytes(image: Image.Image) -> bytes:
    """Encode an image as a legacy ``CF_DIB`` payload (24-bpp BMP without file header)."""
    rgba, effective_alpha = ensure_rgba(image)
    if effective_alpha:
        background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        rgb = Image.alpha_composite(background, rgba).convert("RGB")
    else:
        rgb = rgba.convert("RGB")
    buf = io.BytesIO()
    rgb.save(buf, format="BMP")
    return buf.getvalue()[14:]


def decode_dib_bytes(data: bytes) -> Image.Image:
    """Decode a ``CF_DIB`` payload by prepending a reconstructed ``BITMAPFILEHEADER``."""
    if len(data) < 40:
        raise ValueError(f"DIB payload too short: {len(data)} bytes")

    header_size, _width, _height, _planes, bit_count, compression = struct.unpack_from(
        "<IiiHHI", data, 0
    )
    clr_used = struct.unpack_from("<I", data, 32)[0]
    if header_size == 40 and compression == _BI_BITFIELDS:
        extra_bytes = 12
    elif clr_used > 0:
        extra_bytes = clr_used * 4
    elif bit_count <= 8:
        extra_bytes = (1 << bit_count) * 4
    else:
        extra_bytes = 0

    bf_off_bits = 14 + header_size + extra_bytes
    bf_size = 14 + len(data)
    bmp_header = struct.pack("<2sIHHI", b"BM", bf_size, 0, 0, bf_off_bits)
    try:
        with Image.open(io.BytesIO(bmp_header + data)) as img:
            img.load()
            rgba, _ = ensure_rgba(img)
            return rgba
    except Exception:
        with Image.open(io.BytesIO(data), formats=["DIB"]) as img:
            img.load()
            rgba, _ = ensure_rgba(img)
            return rgba


def _default_image_grab() -> object:
    from PIL import ImageGrab

    return ImageGrab.grabclipboard()


def normalize_grabbed_image(grabbed: object) -> Image.Image | None:
    """Convert an ``ImageGrab.grabclipboard()`` result to RGBA, or return None."""
    if not isinstance(grabbed, Image.Image):
        return None
    rgba, _ = ensure_rgba(grabbed)
    return rgba


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _BITMAP(ctypes.Structure):
        _fields_ = [
            ("bmType", wintypes.LONG),
            ("bmWidth", wintypes.LONG),
            ("bmHeight", wintypes.LONG),
            ("bmWidthBytes", wintypes.LONG),
            ("bmPlanes", wintypes.WORD),
            ("bmBitsPixel", wintypes.WORD),
            ("bmBits", ctypes.c_void_p),
        ]

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    class _BITMAPINFO(ctypes.Structure):
        _fields_ = [
            ("bmiHeader", _BITMAPINFOHEADER),
            ("bmiColors", wintypes.DWORD * 3),
        ]

    _user32.OpenClipboard.argtypes = [wintypes.HWND]
    _user32.OpenClipboard.restype = wintypes.BOOL
    _user32.CloseClipboard.argtypes = []
    _user32.CloseClipboard.restype = wintypes.BOOL
    _user32.EmptyClipboard.argtypes = []
    _user32.EmptyClipboard.restype = wintypes.BOOL
    _user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    _user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    _user32.GetClipboardData.argtypes = [wintypes.UINT]
    _user32.GetClipboardData.restype = wintypes.HANDLE
    _user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    _user32.SetClipboardData.restype = wintypes.HANDLE
    _user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    _user32.RegisterClipboardFormatW.restype = wintypes.UINT
    _user32.GetClipboardSequenceNumber.argtypes = []
    _user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
    _user32.GetDC.argtypes = [wintypes.HWND]
    _user32.GetDC.restype = wintypes.HDC
    _user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    _user32.ReleaseDC.restype = ctypes.c_int

    _gdi32.GetObjectW.argtypes = [wintypes.HGDIOBJ, ctypes.c_int, ctypes.c_void_p]
    _gdi32.GetObjectW.restype = ctypes.c_int
    _gdi32.GetDIBits.argtypes = [
        wintypes.HDC,
        wintypes.HBITMAP,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.c_void_p,
        ctypes.POINTER(_BITMAPINFO),
        wintypes.UINT,
    ]
    _gdi32.GetDIBits.restype = ctypes.c_int

    _kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    _kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    _kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalLock.restype = ctypes.c_void_p
    _kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalUnlock.restype = wintypes.BOOL
    _kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalSize.restype = ctypes.c_size_t
    _kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalFree.restype = wintypes.HGLOBAL

    def _alloc_hglobal(payload: bytes) -> int:
        handle = _kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(payload))
        if not handle:
            raise ClipboardError("GlobalAlloc failed while preparing clipboard data")
        ptr = _kernel32.GlobalLock(handle)
        if not ptr:
            _kernel32.GlobalFree(handle)
            raise ClipboardError("GlobalLock failed while preparing clipboard data")
        try:
            ctypes.memmove(ptr, payload, len(payload))
        finally:
            _kernel32.GlobalUnlock(handle)
        return int(handle)

    def _read_hglobal(fmt: int) -> bytes | None:
        handle = _user32.GetClipboardData(fmt)
        if not handle:
            return None
        size = int(_kernel32.GlobalSize(handle))
        if size <= 0:
            return None
        ptr = _kernel32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.string_at(ptr, size)
        finally:
            _kernel32.GlobalUnlock(handle)

    def _read_cf_bitmap() -> Image.Image | None:
        """Read a ``CF_BITMAP`` (``HBITMAP``) handle into a normalized RGBA image."""
        hbitmap = _user32.GetClipboardData(CF_BITMAP)
        if not hbitmap:
            return None

        bm = _BITMAP()
        if not _gdi32.GetObjectW(hbitmap, ctypes.sizeof(_BITMAP), ctypes.byref(bm)):
            return None
        width = int(bm.bmWidth)
        height = abs(int(bm.bmHeight))
        if width <= 0 or height <= 0:
            return None

        hdc = _user32.GetDC(None)
        if not hdc:
            return None
        try:
            bmi = _BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = width
            bmi.bmiHeader.biHeight = -height  # top-down rows
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = _BI_RGB
            bmi.bmiHeader.biSizeImage = width * height * 4

            buf = ctypes.create_string_buffer(width * height * 4)
            scanlines = _gdi32.GetDIBits(hdc, hbitmap, 0, height, buf, ctypes.byref(bmi), 0)
            if scanlines <= 0:
                return None
        finally:
            _user32.ReleaseDC(None, hdc)

        rgba = Image.frombytes("RGBA", (width, height), buf.raw, "raw", "BGRA")
        if bm.bmBitsPixel < 32 or rgba.getchannel("A").getextrema()[1] == 0:
            rgba.putalpha(255)
        return rgba

    class WindowsClipboardBackend:
        """Win32 clipboard backend supporting PNG, CF_DIBV5, CF_DIB, CF_BITMAP, and ImageGrab."""

        def __init__(
            self,
            open_retries: int = 10,
            retry_delay_s: float = 0.025,
            render_retries: int = 3,
            render_retry_delay_s: float = 0.07,
            image_grab_fn: Callable[[], object] | None = None,
        ) -> None:
            self._open_retries = open_retries
            self._retry_delay_s = retry_delay_s
            self._render_retries = render_retries
            self._render_retry_delay_s = render_retry_delay_s
            self._image_grab_fn = image_grab_fn or _default_image_grab
            self.cf_png = int(_user32.RegisterClipboardFormatW("PNG"))
            self.cf_image_png = int(_user32.RegisterClipboardFormatW("image/png"))

        def get_sequence_number(self) -> int:
            return int(_user32.GetClipboardSequenceNumber())

        def _read_hglobal(self, fmt: int) -> bytes | None:
            return _read_hglobal(fmt)

        def _open_clipboard(self) -> None:
            for attempt in range(self._open_retries):
                if _user32.OpenClipboard(None):
                    return
                if attempt + 1 < self._open_retries:
                    time.sleep(self._retry_delay_s)
            raise ClipboardError("Failed to open Windows clipboard after retries")

        def _read_image_once(self) -> tuple[int, Image.Image | None, bool]:
            advertised = False
            self._open_clipboard()
            try:
                has_png = bool(self.cf_png and _user32.IsClipboardFormatAvailable(self.cf_png))
                has_image_png = bool(
                    self.cf_image_png and _user32.IsClipboardFormatAvailable(self.cf_image_png)
                )
                has_dibv5 = bool(_user32.IsClipboardFormatAvailable(CF_DIBV5))
                has_dib = bool(_user32.IsClipboardFormatAvailable(CF_DIB))
                has_bitmap = bool(_user32.IsClipboardFormatAvailable(CF_BITMAP))
                advertised = has_png or has_image_png or has_dibv5 or has_dib or has_bitmap

                # 1. PNG (registered "PNG", then MIME "image/png")
                for fmt, available in ((self.cf_png, has_png), (self.cf_image_png, has_image_png)):
                    if available:
                        raw = self._read_hglobal(fmt)
                        if raw:
                            try:
                                img = decode_png_bytes(raw)
                                seq = int(_user32.GetClipboardSequenceNumber())
                                return (seq, img, True)
                            except Exception:
                                pass

                # 2. CF_DIBV5
                if has_dibv5:
                    raw = self._read_hglobal(CF_DIBV5)
                    if raw:
                        try:
                            img = decode_dibv5_bytes(raw)
                            seq = int(_user32.GetClipboardSequenceNumber())
                            return (seq, img, True)
                        except Exception:
                            pass

                # 3. CF_DIB
                if has_dib:
                    raw = self._read_hglobal(CF_DIB)
                    if raw:
                        try:
                            img = decode_dib_bytes(raw)
                            seq = int(_user32.GetClipboardSequenceNumber())
                            return (seq, img, True)
                        except Exception:
                            pass

                # 4. CF_BITMAP (HBITMAP)
                if has_bitmap:
                    try:
                        img = _read_cf_bitmap()
                        if img is not None:
                            rgba, _ = ensure_rgba(img)
                            seq = int(_user32.GetClipboardSequenceNumber())
                            return (seq, rgba, True)
                    except Exception:
                        pass

                seq = int(_user32.GetClipboardSequenceNumber())
            finally:
                _user32.CloseClipboard()

            # 5. Safe ImageGrab.grabclipboard() fallback (clipboard is closed here).
            try:
                grabbed = self._image_grab_fn()
                img = normalize_grabbed_image(grabbed)
                if img is not None:
                    seq = int(_user32.GetClipboardSequenceNumber())
                    return (seq, img, True)
            except Exception:
                pass
            return (seq, None, advertised)

        def read_image(self) -> tuple[int, Image.Image | None]:
            seq, image, advertised = self._read_image_once()
            if image is not None:
                return (seq, image)
            # Retry briefly if an image format is advertised but delayed rendering wasn't ready yet.
            if advertised:
                for _ in range(self._render_retries):
                    time.sleep(self._render_retry_delay_s)
                    try:
                        seq, image, _ = self._read_image_once()
                    except ClipboardError:
                        continue
                    if image is not None:
                        return (seq, image)
            return (seq, None)

        def write_image(
            self,
            image: Image.Image,
            expected_sequence: int | None = None,
        ) -> int:
            """Atomically prepare PNG, CF_DIBV5, and CF_DIB before emptying clipboard."""
            payloads: list[tuple[int, bytes]] = []
            if self.cf_png:
                payloads.append((self.cf_png, encode_png_bytes(image)))
            payloads.append((CF_DIBV5, encode_dibv5_bytes(image)))
            payloads.append((CF_DIB, encode_dib_bytes(image)))

            handles: list[tuple[int, int]] = []
            try:
                for fmt, data in payloads:
                    handles.append((fmt, _alloc_hglobal(data)))
            except Exception:
                for _, handle in handles:
                    _kernel32.GlobalFree(handle)
                raise

            self._open_clipboard()
            is_open = True
            try:
                current_seq = int(_user32.GetClipboardSequenceNumber())
                if expected_sequence is not None and current_seq != expected_sequence:
                    for _, handle in handles:
                        _kernel32.GlobalFree(handle)
                    raise StaleClipboardError(
                        f"Clipboard sequence changed ({expected_sequence} -> {current_seq})"
                    )

                if not _user32.EmptyClipboard():
                    for _, handle in handles:
                        _kernel32.GlobalFree(handle)
                    raise ClipboardError("EmptyClipboard failed")

                transferred = 0
                pending = list(handles)
                handles.clear()
                for fmt, handle in pending:
                    if _user32.SetClipboardData(fmt, handle):
                        transferred += 1
                    else:
                        _kernel32.GlobalFree(handle)
                if transferred == 0:
                    raise ClipboardError("SetClipboardData failed for all formats")

                # Windows bumps GetClipboardSequenceNumber() during CloseClipboard()
                # when synthesizing delayed formats; read the sequence after closing.
                _user32.CloseClipboard()
                is_open = False
                return int(_user32.GetClipboardSequenceNumber())
            except Exception:
                for _, handle in handles:
                    _kernel32.GlobalFree(handle)
                raise
            finally:
                if is_open:
                    _user32.CloseClipboard()

else:

    class WindowsClipboardBackend:  # pragma: no cover - non-Windows placeholder
        """Stub raising clearly on non-Windows platforms."""

        def get_sequence_number(self) -> int:
            raise NotImplementedError("WindowsClipboardBackend requires Windows")

        def read_image(self) -> tuple[int, Image.Image | None]:
            raise NotImplementedError("WindowsClipboardBackend requires Windows")

        def write_image(
            self,
            image: Image.Image,
            expected_sequence: int | None = None,
        ) -> int:
            raise NotImplementedError("WindowsClipboardBackend requires Windows")
