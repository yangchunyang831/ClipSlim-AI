"""Windows-only integration tests covering real clipboard, focus, and WM_CLIPBOARDUPDATE."""

from __future__ import annotations

import ctypes
import sys
import time
from collections.abc import Iterator
from ctypes import wintypes

import pytest
from PIL import Image, ImageDraw, ImageGrab

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows-only integration test")

if sys.platform == "win32":
    from clipslim_ai.app import ClipSlimApp, ResizeTask
    from clipslim_ai.clipboard_formats import (
        CF_BITMAP,
        CF_DIB,
        CF_DIBV5,
        WindowsClipboardBackend,
        decode_dib_bytes,
        decode_dibv5_bytes,
        decode_png_bytes,
    )
    from clipslim_ai.clipboard_listener import WindowsClipboardListener
    from clipslim_ai.image_resize import compute_image_hash
    from clipslim_ai.image_rules import evaluate_image_rules
    from clipslim_ai.popup_window import PopupWindow
    from clipslim_ai.settings import AppSettings

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _CF_UNICODETEXT = 13
    _GMEM_MOVEABLE = 0x0002
    _GWL_EXSTYLE = -20
    _WS_EX_NOACTIVATE = 0x08000000
    _PM_REMOVE = 1
    _WM_LBUTTONDOWN = 0x0201
    _WM_LBUTTONUP = 0x0202
    _WM_RENDERFORMAT = 0x0305
    _WM_RENDERALLFORMATS = 0x0306
    _WM_DESTROY = 0x0002

    _WNDPROC = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    )

    class _WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT),
            ("lpfnWndProc", _WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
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

    _user32.GetForegroundWindow.argtypes = []
    _user32.GetForegroundWindow.restype = wintypes.HWND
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
    _user32.PeekMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
        wintypes.UINT,
    ]
    _user32.PeekMessageW.restype = wintypes.BOOL
    _user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    _user32.TranslateMessage.restype = wintypes.BOOL
    _user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    _user32.DispatchMessageW.restype = ctypes.c_ssize_t
    _user32.SendMessageW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    _user32.SendMessageW.restype = ctypes.c_ssize_t
    _user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    _user32.RegisterClassW.argtypes = [ctypes.POINTER(_WNDCLASSW)]
    _user32.RegisterClassW.restype = wintypes.ATOM
    _user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    _user32.UnregisterClassW.restype = wintypes.BOOL
    _user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    ]
    _user32.CreateWindowExW.restype = wintypes.HWND
    _user32.DestroyWindow.argtypes = [wintypes.HWND]
    _user32.DestroyWindow.restype = wintypes.BOOL
    _user32.DefWindowProcW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    _user32.DefWindowProcW.restype = ctypes.c_ssize_t

    _gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC,
        ctypes.POINTER(_BITMAPINFO),
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.HANDLE,
        wintypes.DWORD,
    ]
    _gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    _gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    _gdi32.DeleteObject.restype = wintypes.BOOL

    _kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    _kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    _kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    _kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    _kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalLock.restype = ctypes.c_void_p
    _kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalUnlock.restype = wintypes.BOOL
    _kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalSize.restype = ctypes.c_size_t


def _pump_messages() -> None:
    msg = wintypes.MSG()
    while _user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, _PM_REMOVE):
        _user32.TranslateMessage(ctypes.byref(msg))
        _user32.DispatchMessageW(ctypes.byref(msg))


def _backup_clipboard() -> tuple[str | None, Image.Image | None]:
    saved_text: str | None = None
    saved_img: Image.Image | None = None
    cb = WindowsClipboardBackend()
    for _ in range(5):
        if _user32.OpenClipboard(None):
            try:
                if _user32.IsClipboardFormatAvailable(_CF_UNICODETEXT):
                    h = _user32.GetClipboardData(_CF_UNICODETEXT)
                    if h:
                        size = int(_kernel32.GlobalSize(h))
                        ptr = _kernel32.GlobalLock(h)
                        if ptr:
                            try:
                                saved_text = (
                                    ctypes.string_at(ptr, size).decode("utf-16-le").rstrip("\x00")
                                )
                            finally:
                                _kernel32.GlobalUnlock(h)
            finally:
                _user32.CloseClipboard()
            break
        time.sleep(0.02)
    if saved_text is None:
        _, saved_img = cb.read_image()
    return (saved_text, saved_img)


def _restore_clipboard(saved_text: str | None, saved_img: Image.Image | None) -> None:
    if saved_text is not None:
        raw = (saved_text + "\x00").encode("utf-16-le")
        for _ in range(5):
            if _user32.OpenClipboard(None):
                try:
                    _user32.EmptyClipboard()
                    h = _kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(raw))
                    ptr = _kernel32.GlobalLock(h)
                    ctypes.memmove(ptr, raw, len(raw))
                    _kernel32.GlobalUnlock(h)
                    _user32.SetClipboardData(_CF_UNICODETEXT, h)
                finally:
                    _user32.CloseClipboard()
                return
            time.sleep(0.02)
    elif saved_img is not None:
        WindowsClipboardBackend().write_image(saved_img)
    else:
        for _ in range(5):
            if _user32.OpenClipboard(None):
                try:
                    _user32.EmptyClipboard()
                finally:
                    _user32.CloseClipboard()
                return
            time.sleep(0.02)


@pytest.fixture()
def preserve_clipboard() -> Iterator[None]:
    saved_text, saved_img = _backup_clipboard()
    try:
        yield
    finally:
        _restore_clipboard(saved_text, saved_img)


def _make_sample_image(size: tuple[int, int], fill: tuple[int, int, int, int]) -> Image.Image:
    img = Image.new("RGBA", size, fill)
    draw = ImageDraw.Draw(img)
    draw.rectangle((40, 40, size[0] - 40, size[1] - 40), fill=(fill[0], fill[1], fill[2], 128))
    return img


def test_real_clipboard_writes_png_dibv5_and_dib(preserve_clipboard: None) -> None:
    cb = WindowsClipboardBackend()
    img = _make_sample_image((320, 180), (20, 120, 220, 255))
    written_seq = cb.write_image(img)
    assert cb.get_sequence_number() == written_seq

    assert _user32.OpenClipboard(None)
    try:
        assert bool(_user32.IsClipboardFormatAvailable(cb.cf_png)) is True
        assert bool(_user32.IsClipboardFormatAvailable(CF_DIBV5)) is True
        assert bool(_user32.IsClipboardFormatAvailable(CF_DIB)) is True

        for fmt, decoder in (
            (cb.cf_png, decode_png_bytes),
            (CF_DIBV5, decode_dibv5_bytes),
            (CF_DIB, decode_dib_bytes),
        ):
            handle = _user32.GetClipboardData(fmt)
            assert handle
            size = int(_kernel32.GlobalSize(handle))
            ptr = _kernel32.GlobalLock(handle)
            try:
                raw = ctypes.string_at(ptr, size)
            finally:
                _kernel32.GlobalUnlock(handle)
            decoded = decoder(raw)
            assert decoded.size == (320, 180)
    finally:
        _user32.CloseClipboard()

    grabbed = ImageGrab.grabclipboard()
    assert isinstance(grabbed, Image.Image)
    assert grabbed.size == (320, 180)


def test_popup_uses_noactivate_and_does_not_steal_focus() -> None:
    confirmed: list[tuple[int, str]] = []
    dismissed: list[int] = []
    quit_calls: list[bool] = []
    fg_before = int(_user32.GetForegroundWindow() or 0)
    popup = PopupWindow(
        settings=AppSettings(),
        on_confirm_ai=lambda cid, preset: confirmed.append((cid, preset)),
        on_keep_original=lambda cid: dismissed.append(cid),
        on_quit=lambda: quit_calls.append(True),
    )
    try:
        _pump_messages()
        assert int(_user32.GetForegroundWindow() or 0) == fg_before

        popup.show_or_replace(1, evaluate_image_rules(2560, 1440))
        _pump_messages()
        assert popup.is_visible is True
        assert popup.hwnd is not None
        ex_style = int(_user32.GetWindowLongPtrW(popup.hwnd, _GWL_EXSTYLE))
        assert (ex_style & _WS_EX_NOACTIVATE) != 0
        assert int(_user32.GetForegroundWindow() or 0) == fg_before

        # Replace in-place with an ultrawide capture without stealing focus.
        popup.show_or_replace(2, evaluate_image_rules(3440, 1440))
        _pump_messages()
        assert popup.active_capture_id == 2
        assert int(_user32.GetForegroundWindow() or 0) == fg_before

        # Simulate clicking the "用于 AI 输入" button; focus must still remain untouched.
        btn = popup.get_hitbox("confirm_ai")
        assert btn is not None
        cx = (btn.rect[0] + btn.rect[2]) // 2
        cy = (btn.rect[1] + btn.rect[3]) // 2
        lparam = (cy << 16) | (cx & 0xFFFF)
        _user32.SendMessageW(popup.hwnd, _WM_LBUTTONDOWN, 1, lparam)
        _user32.SendMessageW(popup.hwnd, _WM_LBUTTONUP, 0, lparam)
        _pump_messages()

        assert confirmed == [(2, "balanced")]
        assert popup.is_visible is False
        assert int(_user32.GetForegroundWindow() or 0) == fg_before

        # Clicking top-right "×" only dismisses the popup (keeps original & keeps app running).
        popup.show_or_replace(3, evaluate_image_rules(2560, 1440))
        _pump_messages()
        close_btn = popup.get_hitbox("close_popup")
        assert close_btn is not None
        assert popup.get_hitbox("quit") is None
        x_cx = (close_btn.rect[0] + close_btn.rect[2]) // 2
        x_cy = (close_btn.rect[1] + close_btn.rect[3]) // 2
        x_lparam = (x_cy << 16) | (x_cx & 0xFFFF)
        _user32.SendMessageW(popup.hwnd, _WM_LBUTTONDOWN, 1, x_lparam)
        _user32.SendMessageW(popup.hwnd, _WM_LBUTTONUP, 0, x_lparam)
        _pump_messages()

        assert dismissed == [3]
        assert quit_calls == []
        assert popup.is_visible is False
        assert int(_user32.GetForegroundWindow() or 0) == fg_before
    finally:
        popup.destroy()


def test_listener_debounces_and_end_to_end_anti_loop(preserve_clipboard: None) -> None:
    cb = WindowsClipboardBackend()
    app = ClipSlimApp(settings=AppSettings(debounce_ms=120), clipboard=cb)
    updates: list[int] = []

    def on_update(seq: int) -> None:
        updates.append(seq)
        app.handle_clipboard_update(seq)

    listener = WindowsClipboardListener(on_update, debounce_ms=120)
    listener.start()
    try:
        # Simulate two rapid screenshots; latest (3840x2160) must win.
        img1 = _make_sample_image((2560, 1440), (200, 40, 40, 255))
        img2 = _make_sample_image((3840, 2160), (40, 180, 90, 255))
        cb.write_image(img1)
        first_seen_id: int | None = None
        time.sleep(0.03)
        seq2 = cb.write_image(img2)

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            cur = app.state_machine.active_capture
            if cur is not None:
                if first_seen_id is None and cur.clipboard_sequence != seq2:
                    first_seen_id = cur.capture_id
                if cur.clipboard_sequence == seq2:
                    break
            time.sleep(0.03)

        active = app.state_machine.active_capture
        assert active is not None
        assert active.clipboard_sequence == seq2
        assert active.image_hash == compute_image_hash(img2)

        # If an earlier capture was briefly seen, attempting to validate it must fail.
        if first_seen_id is not None and first_seen_id != active.capture_id:
            assert (
                app.state_machine.validate_click(first_seen_id, seq2, active.image_hash)
                is None
            )

        # Confirm active capture and verify no self-trigger loop happens.
        before_count = len(updates)
        app._process_resize_task(ResizeTask(capture_id=active.capture_id, preset="balanced"))
        time.sleep(0.35)

        cur_seq, cur_img = cb.read_image()
        assert cur_seq != seq2
        assert cur_img is not None
        assert cur_img.size == (1280, 720)
        assert cur_img.mode == "RGBA"
        assert app.state_machine.active_capture is None
        assert len(updates) <= before_count + 1
    finally:
        listener.stop()


def _create_solid_hbitmap(width: int, height: int, b: int, g: int, r: int, a: int = 255) -> int:
    bmi = _BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = width
    bmi.bmiHeader.biHeight = -height
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = 0  # BI_RGB
    bmi.bmiHeader.biSizeImage = width * height * 4
    bits = ctypes.c_void_p()
    hbm = _gdi32.CreateDIBSection(None, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
    assert hbm and bits.value
    payload = bytes([b, g, r, a]) * (width * height)
    ctypes.memmove(bits.value, payload, len(payload))
    return int(hbm)


def _set_clipboard_text(text: str) -> None:
    raw = (text + "\x00").encode("utf-16-le")
    assert _user32.OpenClipboard(None)
    try:
        _user32.EmptyClipboard()
        h = _kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(raw))
        ptr = _kernel32.GlobalLock(h)
        ctypes.memmove(ptr, raw, len(raw))
        _kernel32.GlobalUnlock(h)
        _user32.SetClipboardData(_CF_UNICODETEXT, h)
    finally:
        _user32.CloseClipboard()


def _get_clipboard_text() -> str | None:
    assert _user32.OpenClipboard(None)
    try:
        if not _user32.IsClipboardFormatAvailable(_CF_UNICODETEXT):
            return None
        h = _user32.GetClipboardData(_CF_UNICODETEXT)
        if not h:
            return None
        size = int(_kernel32.GlobalSize(h))
        ptr = _kernel32.GlobalLock(h)
        try:
            return ctypes.string_at(ptr, size).decode("utf-16-le").rstrip("\x00")
        finally:
            _kernel32.GlobalUnlock(h)
    finally:
        _user32.CloseClipboard()


def test_cf_bitmap_only_clipboard_reads_as_rgba(preserve_clipboard: None) -> None:
    hbm = _create_solid_hbitmap(64, 36, b=210, g=130, r=45, a=255)
    assert _user32.OpenClipboard(None)
    try:
        _user32.EmptyClipboard()
        if not _user32.SetClipboardData(CF_BITMAP, hbm):
            _gdi32.DeleteObject(hbm)
            pytest.fail("SetClipboardData(CF_BITMAP) failed")
    finally:
        _user32.CloseClipboard()

    # Force direct CF_BITMAP path (ignoring auto-synthesized DIB/DIBV5) and disable ImageGrab fallback.
    cb = WindowsClipboardBackend(image_grab_fn=lambda: None, render_retries=0)
    assert _user32.OpenClipboard(None)
    try:
        assert bool(_user32.IsClipboardFormatAvailable(cb.cf_png)) is False
        assert bool(_user32.IsClipboardFormatAvailable(CF_BITMAP)) is True
    finally:
        _user32.CloseClipboard()

    cb._read_hglobal = lambda _fmt: None  # type: ignore[method-assign]
    seq, img = cb.read_image()
    assert seq > 0
    assert img is not None
    assert img.mode == "RGBA"
    assert img.size == (64, 36)
    assert img.getpixel((10, 10)) == (45, 130, 210, 255)


def test_delayed_rendering_wm_renderformat_cf_bitmap(preserve_clipboard: None) -> None:
    rendered_formats: list[int] = []

    def wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == _WM_RENDERFORMAT:
            fmt = int(wparam)
            rendered_formats.append(fmt)
            if fmt == CF_BITMAP:
                hbm = _create_solid_hbitmap(96, 48, b=30, g=175, r=90, a=255)
                if not _user32.SetClipboardData(CF_BITMAP, hbm):
                    _gdi32.DeleteObject(hbm)
            return 0
        if msg == _WM_RENDERALLFORMATS:
            return 0
        if msg == _WM_DESTROY:
            return 0
        return int(_user32.DefWindowProcW(hwnd, msg, wparam, lparam))

    hinstance = _kernel32.GetModuleHandleW(None)
    cls_name = f"ClipSlimDelayedRenderTest_{time.monotonic_ns()}"
    cb_proc = _WNDPROC(wnd_proc)
    wc = _WNDCLASSW()
    wc.lpfnWndProc = cb_proc
    wc.hInstance = hinstance
    wc.lpszClassName = cls_name
    assert _user32.RegisterClassW(ctypes.byref(wc))
    owner_hwnd = _user32.CreateWindowExW(
        0, cls_name, "DelayedOwner", 0, 0, 0, 0, 0, wintypes.HWND(-3), None, hinstance, None
    )
    assert owner_hwnd
    try:
        assert _user32.OpenClipboard(owner_hwnd)
        try:
            _user32.EmptyClipboard()
            # NULL handle registers Win32 delayed rendering, like Win+Shift+S / OLE sources.
            _user32.SetClipboardData(CF_BITMAP, None)
        finally:
            _user32.CloseClipboard()

        cb = WindowsClipboardBackend(image_grab_fn=lambda: None, render_retries=1)
        cb._read_hglobal = lambda _fmt: None  # type: ignore[method-assign]
        seq, img = cb.read_image()
        assert seq > 0
        assert CF_BITMAP in rendered_formats
        assert img is not None
        assert img.mode == "RGBA"
        assert img.size == (96, 48)
        assert img.getpixel((5, 5)) == (90, 175, 30, 255)
    finally:
        _user32.DestroyWindow(owner_hwnd)
        _user32.UnregisterClassW(cls_name, hinstance)


def test_imagegrab_fallback_converts_rgba_and_failure_keeps_clipboard(
    preserve_clipboard: None,
) -> None:
    sentinel = "clipslim-preserve-me-123"
    _set_clipboard_text(sentinel)

    def failing_grab() -> object:
        raise RuntimeError("simulated ImageGrab failure")

    cb_fail = WindowsClipboardBackend(image_grab_fn=failing_grab, render_retries=0)
    seq, img = cb_fail.read_image()
    assert seq > 0
    assert img is None
    assert _get_clipboard_text() == sentinel

    cb_rgb = WindowsClipboardBackend(
        image_grab_fn=lambda: Image.new("RGB", (80, 40), (11, 22, 33)),
        render_retries=0,
    )
    _seq2, img2 = cb_rgb.read_image()
    assert img2 is not None
    assert img2.mode == "RGBA"
    assert img2.size == (80, 40)
    assert img2.getpixel((0, 0)) == (11, 22, 33, 255)
    # Fallback read must never clear or overwrite existing clipboard contents.
    assert _get_clipboard_text() == sentinel
