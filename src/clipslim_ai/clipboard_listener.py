"""Windows message-only clipboard listener with update coalescing/debounce."""

from __future__ import annotations

import logging
import sys
import threading
import time
from collections.abc import Callable

logger = logging.getLogger(__name__)

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_CLIPBOARDUPDATE = 0x031D


class DebounceDispatcher:
    """Coalesce burst clipboard notifications into a single delayed callback."""

    def __init__(self, debounce_ms: int, callback: Callable[[int], None]) -> None:
        self._delay_s = max(0.0, debounce_ms / 1000.0)
        self._callback = callback
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._latest_sequence: int | None = None
        self._closed = False

    def trigger(self, sequence: int) -> None:
        """Schedule (or reschedule) callback execution with the latest sequence."""
        with self._lock:
            if self._closed:
                return
            self._latest_sequence = sequence
            if self._timer is not None:
                self._timer.cancel()
            timer = threading.Timer(self._delay_s, self._fire)
            timer.daemon = True
            self._timer = timer
            timer.start()

    def _fire(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._timer = None
            seq = self._latest_sequence
        if seq is not None:
            try:
                self._callback(seq)
            except Exception:
                logger.exception("Clipboard debounce callback failed")

    def close(self) -> None:
        """Cancel any pending notification and ignore future triggers."""
        with self._lock:
            self._closed = True
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _LRESULT = ctypes.c_ssize_t
    _WNDPROC = ctypes.WINFUNCTYPE(
        _LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    )
    _HWND_MESSAGE = wintypes.HWND(-3)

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

    _kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    _kernel32.GetModuleHandleW.restype = wintypes.HMODULE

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
    _user32.DefWindowProcW.restype = _LRESULT
    _user32.AddClipboardFormatListener.argtypes = [wintypes.HWND]
    _user32.AddClipboardFormatListener.restype = wintypes.BOOL
    _user32.RemoveClipboardFormatListener.argtypes = [wintypes.HWND]
    _user32.RemoveClipboardFormatListener.restype = wintypes.BOOL
    _user32.GetClipboardSequenceNumber.argtypes = []
    _user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
    _user32.GetMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
    ]
    _user32.GetMessageW.restype = wintypes.BOOL
    _user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    _user32.TranslateMessage.restype = wintypes.BOOL
    _user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    _user32.DispatchMessageW.restype = _LRESULT
    _user32.PostMessageW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    _user32.PostMessageW.restype = wintypes.BOOL
    _user32.PostQuitMessage.argtypes = [ctypes.c_int]
    _user32.PostQuitMessage.restype = None

    class WindowsClipboardListener:
        """Listen to ``WM_CLIPBOARDUPDATE`` on a dedicated message-only Win32 window."""

        def __init__(
            self,
            on_clipboard_update: Callable[[int], None],
            debounce_ms: int = 150,
        ) -> None:
            self._debouncer = DebounceDispatcher(debounce_ms, on_clipboard_update)
            self._ready = threading.Event()
            self._thread: threading.Thread | None = None
            self._hwnd: int | None = None
            self._startup_error: BaseException | None = None
            self._class_name = f"ClipSlimAIClipboardListener_{id(self)}_{time.monotonic_ns()}"
            self._wndproc: _WNDPROC | None = None

        @property
        def is_running(self) -> bool:
            return self._thread is not None and self._thread.is_alive()

        def start(self, timeout_s: float = 5.0) -> None:
            """Start the listener thread and wait until registered."""
            if self.is_running:
                return
            self._ready.clear()
            self._startup_error = None
            self._thread = threading.Thread(
                target=self._run_message_loop,
                name="ClipSlim-ClipboardListener",
                daemon=True,
            )
            self._thread.start()
            if not self._ready.wait(timeout=timeout_s):
                raise RuntimeError("Timed out starting Windows clipboard listener")
            if self._startup_error is not None:
                raise RuntimeError("Failed to start Windows clipboard listener") from self._startup_error

        def stop(self, timeout_s: float = 3.0) -> None:
            """Unregister listener, exit message loop, and cancel pending debounce timers."""
            self._debouncer.close()
            hwnd = self._hwnd
            if hwnd:
                _user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            thread = self._thread
            if thread is not None and thread.is_alive():
                thread.join(timeout=timeout_s)
            self._thread = None

        def _wnd_proc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == WM_CLIPBOARDUPDATE:
                seq = int(_user32.GetClipboardSequenceNumber())
                self._debouncer.trigger(seq)
                return 0
            if msg == WM_CLOSE:
                _user32.RemoveClipboardFormatListener(hwnd)
                _user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                _user32.PostQuitMessage(0)
                return 0
            return int(_user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        def _run_message_loop(self) -> None:
            hinstance = _kernel32.GetModuleHandleW(None)
            self._wndproc = _WNDPROC(self._wnd_proc)
            wc = _WNDCLASSW()
            wc.lpfnWndProc = self._wndproc
            wc.hInstance = hinstance
            wc.lpszClassName = self._class_name

            registered = False
            hwnd = None
            try:
                atom = _user32.RegisterClassW(ctypes.byref(wc))
                if not atom:
                    raise ctypes.WinError(ctypes.get_last_error())
                registered = True

                hwnd = _user32.CreateWindowExW(
                    0,
                    self._class_name,
                    "ClipSlim-AI Listener",
                    0,
                    0,
                    0,
                    0,
                    0,
                    _HWND_MESSAGE,
                    None,
                    hinstance,
                    None,
                )
                if not hwnd:
                    raise ctypes.WinError(ctypes.get_last_error())

                if not _user32.AddClipboardFormatListener(hwnd):
                    raise ctypes.WinError(ctypes.get_last_error())

                self._hwnd = int(hwnd)
                self._ready.set()

                msg = wintypes.MSG()
                while True:
                    res = _user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                    if res <= 0:
                        break
                    _user32.TranslateMessage(ctypes.byref(msg))
                    _user32.DispatchMessageW(ctypes.byref(msg))
            except BaseException as exc:
                self._startup_error = exc
                self._ready.set()
            finally:
                if hwnd:
                    _user32.RemoveClipboardFormatListener(hwnd)
                    _user32.DestroyWindow(hwnd)
                self._hwnd = None
                if registered:
                    _user32.UnregisterClassW(self._class_name, hinstance)

else:

    class WindowsClipboardListener:  # pragma: no cover - non-Windows placeholder
        """Stub raising clearly on non-Windows platforms."""

        def __init__(
            self,
            on_clipboard_update: Callable[[int], None],
            debounce_ms: int = 150,
        ) -> None:
            self._debouncer = DebounceDispatcher(debounce_ms, on_clipboard_update)

        def start(self, timeout_s: float = 5.0) -> None:
            raise NotImplementedError("WindowsClipboardListener requires Windows")

        def stop(self, timeout_s: float = 3.0) -> None:
            self._debouncer.close()
