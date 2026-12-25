"""Pure-Win32 non-activating floating decision popup (zero Tkinter dependency)."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from dataclasses import dataclass

from clipslim_ai.image_rules import ResizePlan, evaluate_image_rules
from clipslim_ai.settings import AppSettings, PresetName

_PRESET_ORDER: tuple[tuple[PresetName, str], ...] = (
    ("economy", "省流 1080"),
    ("balanced", "均衡 1280"),
    ("fidelity", "高清 1568"),
    ("original", "原图"),
)

# Win32 window style & message constants.
_GWL_EXSTYLE = -20
_WS_POPUP = 0x80000000
_WS_EX_TOPMOST = 0x00000008
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_NOACTIVATE = 0x08000000
_HWND_TOPMOST = -1
_SWP_NOACTIVATE = 0x0010
_SWP_SHOWWINDOW = 0x0040
_SW_HIDE = 0
_SW_SHOWNA = 8
_SPI_GETWORKAREA = 0x0030

_WM_DESTROY = 0x0002
_WM_PAINT = 0x000F
_WM_ERASEBKGND = 0x0014
_WM_MOUSEACTIVATE = 0x0021
_WM_TIMER = 0x0113
_WM_MOUSEMOVE = 0x0200
_WM_LBUTTONDOWN = 0x0201
_WM_LBUTTONUP = 0x0202
WM_APP_WAKE = 0x8001

_MA_NOACTIVATE = 3
_TRANSPARENT = 1
_CLEARTYPE_QUALITY = 5
_DEFAULT_CHARSET = 1
_FW_NORMAL = 400
_FW_SEMIBOLD = 600
_FW_BOLD = 700
_NULL_PEN = 8
_DT_LEFT = 0x0000
_DT_CENTER = 0x0001
_DT_VCENTER = 0x0004
_DT_SINGLELINE = 0x0020
_DT_NOPREFIX = 0x0800
_DT_END_ELLIPSIS = 0x8000
_IDC_ARROW = 32512
_IDC_HAND = 32649
_TICK_TIMER_ID = 1001

# Card geometry.
_CARD_WIDTH = 368
_CARD_HEIGHT_BASE = 166
_CARD_HEIGHT_NOTICE = 188


def _rgb(r: int, g: int, b: int) -> int:
    """Convert RGB bytes to a Win32 ``COLORREF`` (``0x00BBGGRR``)."""
    return r | (g << 8) | (b << 16)


@dataclass(frozen=True, slots=True)
class HitBox:
    """Interactive rectangle inside the GDI-rendered popup card."""

    action: str
    rect: tuple[int, int, int, int]
    preset: PresetName | None = None

    def contains(self, x: int, y: int) -> bool:
        left, top, right, bottom = self.rect
        return left <= x < right and top <= y < bottom


def compute_layout(has_notice: bool) -> tuple[int, int, list[HitBox]]:
    """Compute card dimensions and hit-boxes (pure geometry helper)."""
    width = _CARD_WIDTH
    height = _CARD_HEIGHT_NOTICE if has_notice else _CARD_HEIGHT_BASE
    pad = 14
    hitboxes: list[HitBox] = [
        HitBox(action="quit", rect=(width - pad - 44, pad - 2, width - pad, pad + 22)),
    ]

    preset_y = 92 if has_notice else 70
    preset_h = 26
    gap = 6
    avail = width - 2 * pad - gap * (len(_PRESET_ORDER) - 1)
    pill_w = avail // len(_PRESET_ORDER)
    cur_x = pad
    for idx, (preset_name, _label) in enumerate(_PRESET_ORDER):
        right = (width - pad) if idx == len(_PRESET_ORDER) - 1 else (cur_x + pill_w)
        hitboxes.append(
            HitBox(action="preset", rect=(cur_x, preset_y, right, preset_y + preset_h), preset=preset_name)
        )
        cur_x = right + gap

    btn_y = preset_y + preset_h + 12
    btn_h = 34
    btn_gap = 8
    btn_w = (width - 2 * pad - btn_gap) // 2
    hitboxes.append(HitBox(action="confirm_ai", rect=(pad, btn_y, pad + btn_w, btn_y + btn_h)))
    hitboxes.append(
        HitBox(action="keep_original", rect=(pad + btn_w + btn_gap, btn_y, width - pad, btn_y + btn_h))
    )
    return (width, height, hitboxes)


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _LRESULT = ctypes.c_ssize_t
    _WNDPROC = ctypes.WINFUNCTYPE(
        _LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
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

    class _PAINTSTRUCT(ctypes.Structure):
        _fields_ = [
            ("hdc", wintypes.HDC),
            ("fErase", wintypes.BOOL),
            ("rcPaint", wintypes.RECT),
            ("fRestore", wintypes.BOOL),
            ("fIncUpdate", wintypes.BOOL),
            ("rgbReserved", ctypes.c_byte * 32),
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
    _user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.ShowWindow.restype = wintypes.BOOL
    _user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    _user32.SetWindowPos.restype = wintypes.BOOL
    _user32.InvalidateRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT), wintypes.BOOL]
    _user32.InvalidateRect.restype = wintypes.BOOL
    _user32.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(_PAINTSTRUCT)]
    _user32.BeginPaint.restype = wintypes.HDC
    _user32.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(_PAINTSTRUCT)]
    _user32.EndPaint.restype = wintypes.BOOL
    _user32.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH]
    _user32.FillRect.restype = ctypes.c_int
    _user32.FrameRect.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH]
    _user32.FrameRect.restype = ctypes.c_int
    _user32.DrawTextW.argtypes = [
        wintypes.HDC,
        wintypes.LPCWSTR,
        ctypes.c_int,
        ctypes.POINTER(wintypes.RECT),
        wintypes.UINT,
    ]
    _user32.DrawTextW.restype = ctypes.c_int
    _user32.PostMessageW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    _user32.PostMessageW.restype = wintypes.BOOL
    _user32.SystemParametersInfoW.argtypes = [
        wintypes.UINT,
        wintypes.UINT,
        ctypes.c_void_p,
        wintypes.UINT,
    ]
    _user32.SystemParametersInfoW.restype = wintypes.BOOL
    _user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
    _user32.LoadCursorW.restype = wintypes.HANDLE
    _user32.SetCursor.argtypes = [wintypes.HANDLE]
    _user32.SetCursor.restype = wintypes.HANDLE
    _user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
    _user32.SetTimer.restype = ctypes.c_size_t
    _user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
    _user32.KillTimer.restype = wintypes.BOOL

    _gdi32.CreateSolidBrush.argtypes = [wintypes.DWORD]
    _gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
    _gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    _gdi32.DeleteObject.restype = wintypes.BOOL
    _gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    _gdi32.SelectObject.restype = wintypes.HGDIOBJ
    _gdi32.GetStockObject.argtypes = [ctypes.c_int]
    _gdi32.GetStockObject.restype = wintypes.HGDIOBJ
    _gdi32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
    _gdi32.SetBkMode.restype = ctypes.c_int
    _gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.DWORD]
    _gdi32.SetTextColor.restype = wintypes.DWORD
    _gdi32.RoundRect.argtypes = [
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
    ]
    _gdi32.RoundRect.restype = wintypes.BOOL
    _gdi32.CreateFontW.argtypes = [
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPCWSTR,
    ]
    _gdi32.CreateFontW.restype = wintypes.HFONT

    def _get_work_area() -> tuple[int, int, int, int]:
        rect = wintypes.RECT()
        if _user32.SystemParametersInfoW(_SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
            return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
        return (0, 0, 1280, 720)

    def _make_rect(bounds: tuple[int, int, int, int]) -> wintypes.RECT:
        return wintypes.RECT(bounds[0], bounds[1], bounds[2], bounds[3])

    def _unpack_lparam_xy(lparam: int) -> tuple[int, int]:
        x = ctypes.c_short(lparam & 0xFFFF).value
        y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
        return (int(x), int(y))

    class PopupWindow:
        """Pure-Win32 floating choice card that never steals focus or auto-dismisses."""

        def __init__(
            self,
            settings: AppSettings,
            on_confirm_ai: Callable[[int, PresetName], None],
            on_keep_original: Callable[[int], None],
            on_quit: Callable[[], None],
            on_wake: Callable[[], None] | None = None,
            on_tick: Callable[[], None] | None = None,
        ) -> None:
            self._settings = settings
            self._on_confirm_ai = on_confirm_ai
            self._on_keep_original = on_keep_original
            self._on_quit = on_quit
            self._on_wake = on_wake
            self._on_tick = on_tick

            self._active_capture_id: int | None = None
            self._active_size: tuple[int, int] | None = None
            self._selected_preset: PresetName = settings.preset
            self._current_plan: ResizePlan | None = None
            self._visible = False
            self._destroyed = False
            self._hover_key: tuple[str, PresetName | None] | None = None
            self._pressed_key: tuple[str, PresetName | None] | None = None

            self._width, self._height, self._hitboxes = compute_layout(has_notice=False)

            self._hinstance = _kernel32.GetModuleHandleW(None)
            self._class_name = f"ClipSlimAIPopup_{id(self)}_{time.monotonic_ns()}"
            self._wndproc = _WNDPROC(self._wnd_proc)
            self._registered = False
            self._hwnd: int | None = None
            self._timer_installed = False

            self._resources: list[int] = []
            self._init_gdi_resources()
            self._create_window()

        @property
        def hwnd(self) -> int | None:
            return self._hwnd

        @property
        def is_visible(self) -> bool:
            return self._visible

        @property
        def active_capture_id(self) -> int | None:
            return self._active_capture_id

        @property
        def selected_preset(self) -> PresetName:
            return self._selected_preset

        def get_hitbox(self, action: str, preset: PresetName | None = None) -> HitBox | None:
            for hb in self._hitboxes:
                if hb.action == action and hb.preset == preset:
                    return hb
            return None

        def _init_gdi_resources(self) -> None:
            def _brush(r: int, g: int, b: int) -> int:
                h = int(_gdi32.CreateSolidBrush(_rgb(r, g, b)))
                self._resources.append(h)
                return h

            def _font(height: int, weight: int) -> int:
                h = int(
                    _gdi32.CreateFontW(
                        -height,
                        0,
                        0,
                        0,
                        weight,
                        0,
                        0,
                        0,
                        _DEFAULT_CHARSET,
                        0,
                        0,
                        _CLEARTYPE_QUALITY,
                        0,
                        "Microsoft YaHei UI",
                    )
                )
                self._resources.append(h)
                return h

            self._br_bg = _brush(30, 35, 42)
            self._br_border = _brush(58, 68, 82)
            self._br_primary = _brush(47, 129, 247)
            self._br_primary_hover = _brush(31, 111, 235)
            self._br_secondary = _brush(49, 57, 69)
            self._br_secondary_hover = _brush(62, 72, 87)
            self._br_pill = _brush(39, 45, 54)
            self._br_pill_active = _brush(59, 79, 107)
            self._br_pill_hover = _brush(50, 60, 74)
            self._br_quit_hover = _brush(48, 56, 68)

            self._font_title = _font(14, _FW_BOLD)
            self._font_dims = _font(13, _FW_NORMAL)
            self._font_notice = _font(11, _FW_NORMAL)
            self._font_small = _font(11, _FW_NORMAL)
            self._font_btn_bold = _font(13, _FW_SEMIBOLD)
            self._font_btn = _font(13, _FW_NORMAL)

            self._cursor_arrow = _user32.LoadCursorW(None, ctypes.cast(_IDC_ARROW, wintypes.LPCWSTR))
            self._cursor_hand = _user32.LoadCursorW(None, ctypes.cast(_IDC_HAND, wintypes.LPCWSTR))

        def _create_window(self) -> None:
            wc = _WNDCLASSW()
            wc.lpfnWndProc = self._wndproc
            wc.hInstance = self._hinstance
            wc.hCursor = self._cursor_arrow
            wc.hbrBackground = self._br_bg
            wc.lpszClassName = self._class_name

            atom = _user32.RegisterClassW(ctypes.byref(wc))
            if not atom:
                raise ctypes.WinError(ctypes.get_last_error())
            self._registered = True

            ex_style = _WS_EX_NOACTIVATE | _WS_EX_TOPMOST | _WS_EX_TOOLWINDOW
            hwnd = _user32.CreateWindowExW(
                ex_style,
                self._class_name,
                "ClipSlim-AI",
                _WS_POPUP,
                0,
                0,
                self._width,
                self._height,
                None,
                None,
                self._hinstance,
                None,
            )
            if not hwnd:
                raise ctypes.WinError(ctypes.get_last_error())
            self._hwnd = int(hwnd)

            if self._on_tick is not None:
                _user32.SetTimer(self._hwnd, _TICK_TIMER_ID, 50, None)
                self._timer_installed = True

        def notify_wake(self) -> None:
            """Wake the main UI message loop immediately from a background thread."""
            hwnd = self._hwnd
            if hwnd and not self._destroyed:
                _user32.PostMessageW(hwnd, WM_APP_WAKE, 0, 0)

        def show_or_replace(self, capture_id: int, plan: ResizePlan) -> None:
            """Display the popup or update it in-place for a newer capture without activating."""
            if self._destroyed or not self._hwnd:
                return
            self._active_capture_id = capture_id
            self._active_size = plan.original_size
            self._selected_preset = plan.preset
            self._current_plan = plan
            self._hover_key = None
            self._pressed_key = None
            self._width, self._height, self._hitboxes = compute_layout(bool(plan.notice))

            margin = 20
            left, top, right, bottom = _get_work_area()
            x = max(left + margin, right - self._width - margin)
            y = max(top + margin, bottom - self._height - margin)

            _user32.SetWindowPos(
                self._hwnd,
                wintypes.HWND(_HWND_TOPMOST),
                x,
                y,
                self._width,
                self._height,
                _SWP_NOACTIVATE | _SWP_SHOWWINDOW,
            )
            _user32.ShowWindow(self._hwnd, _SW_SHOWNA)
            _user32.InvalidateRect(self._hwnd, None, True)
            self._visible = True

        def hide(self, capture_id: int | None = None) -> None:
            """Hide the popup if *capture_id* is None or matches the active capture."""
            if capture_id is not None and self._active_capture_id != capture_id:
                return
            self._active_capture_id = None
            self._active_size = None
            self._current_plan = None
            self._hover_key = None
            self._pressed_key = None
            self._visible = False
            if self._hwnd and not self._destroyed:
                _user32.ShowWindow(self._hwnd, _SW_HIDE)

        def _hit_test(self, x: int, y: int) -> HitBox | None:
            for hb in self._hitboxes:
                if hb.contains(x, y):
                    return hb
            return None

        def _handle_action(self, hb: HitBox) -> None:
            if hb.action == "quit":
                self._on_quit()
            elif hb.action == "preset" and hb.preset is not None:
                self._selected_preset = hb.preset
                if self._active_size is not None and self._active_capture_id is not None:
                    w, h = self._active_size
                    new_plan = evaluate_image_rules(
                        w, h, settings=self._settings, preset_override=hb.preset
                    )
                    self.show_or_replace(self._active_capture_id, new_plan)
            elif hb.action == "confirm_ai":
                cid = self._active_capture_id
                preset = self._selected_preset
                if cid is not None:
                    self.hide(cid)
                    self._on_confirm_ai(cid, preset)
                else:
                    self.hide()
            elif hb.action == "keep_original":
                cid = self._active_capture_id
                self.hide()
                if cid is not None:
                    self._on_keep_original(cid)

        def _draw_rounded(self, hdc: int, bounds: tuple[int, int, int, int], brush: int, radius: int = 8) -> None:
            old_brush = _gdi32.SelectObject(hdc, brush)
            old_pen = _gdi32.SelectObject(hdc, _gdi32.GetStockObject(_NULL_PEN))
            _gdi32.RoundRect(hdc, bounds[0], bounds[1], bounds[2], bounds[3], radius, radius)
            _gdi32.SelectObject(hdc, old_brush)
            _gdi32.SelectObject(hdc, old_pen)

        def _draw_text(
            self,
            hdc: int,
            text: str,
            bounds: tuple[int, int, int, int],
            font: int,
            color: int,
            flags: int,
        ) -> None:
            old_font = _gdi32.SelectObject(hdc, font)
            _gdi32.SetTextColor(hdc, color)
            rc = _make_rect(bounds)
            _user32.DrawTextW(hdc, text, -1, ctypes.byref(rc), flags | _DT_NOPREFIX)
            _gdi32.SelectObject(hdc, old_font)

        def _paint(self, hwnd: int) -> None:
            ps = _PAINTSTRUCT()
            hdc = _user32.BeginPaint(hwnd, ctypes.byref(ps))
            if not hdc:
                return
            try:
                _gdi32.SetBkMode(hdc, _TRANSPARENT)
                full = _make_rect((0, 0, self._width, self._height))
                _user32.FillRect(hdc, ctypes.byref(full), self._br_bg)
                _user32.FrameRect(hdc, ctypes.byref(full), self._br_border)

                pad = 14
                self._draw_text(
                    hdc,
                    "ClipSlim-AI · 发现新截图",
                    (pad, pad, self._width - pad - 50, pad + 22),
                    self._font_title,
                    _rgb(240, 244, 248),
                    _DT_LEFT | _DT_VCENTER | _DT_SINGLELINE,
                )

                quit_hb = self.get_hitbox("quit")
                if quit_hb is not None:
                    if self._hover_key == ("quit", None):
                        self._draw_rounded(hdc, quit_hb.rect, self._br_quit_hover, 6)
                    self._draw_text(
                        hdc,
                        "退出",
                        quit_hb.rect,
                        self._font_small,
                        _rgb(154, 165, 177),
                        _DT_CENTER | _DT_VCENTER | _DT_SINGLELINE,
                    )

                plan = self._current_plan
                if plan is not None:
                    ow, oh = plan.original_size
                    tw, th = plan.target_size
                    if (ow, oh) == (tw, th):
                        dim_text = f"{ow} × {oh} px（保持原尺寸）"
                    else:
                        orig_mp = (ow * oh) / 1_000_000
                        targ_mp = (tw * th) / 1_000_000
                        dim_text = f"{ow}×{oh} ({orig_mp:.2f}MP) → {tw}×{th} ({targ_mp:.2f}MP)"
                    self._draw_text(
                        hdc,
                        dim_text,
                        (pad, 42, self._width - pad, 64),
                        self._font_dims,
                        _rgb(220, 227, 236),
                        _DT_LEFT | _DT_VCENTER | _DT_SINGLELINE | _DT_END_ELLIPSIS,
                    )
                    if plan.notice:
                        self._draw_text(
                            hdc,
                            plan.notice,
                            (pad, 65, self._width - pad, 85),
                            self._font_notice,
                            _rgb(246, 193, 119),
                            _DT_LEFT | _DT_VCENTER | _DT_SINGLELINE | _DT_END_ELLIPSIS,
                        )

                labels_map = dict(_PRESET_ORDER)
                for hb in self._hitboxes:
                    if hb.action == "preset" and hb.preset is not None:
                        is_active = hb.preset == self._selected_preset
                        is_hover = self._hover_key == ("preset", hb.preset)
                        brush = (
                            self._br_pill_active
                            if is_active
                            else (self._br_pill_hover if is_hover else self._br_pill)
                        )
                        color = _rgb(255, 255, 255) if is_active else _rgb(154, 165, 177)
                        self._draw_rounded(hdc, hb.rect, brush, 6)
                        self._draw_text(
                            hdc,
                            labels_map[hb.preset],
                            hb.rect,
                            self._font_small,
                            color,
                            _DT_CENTER | _DT_VCENTER | _DT_SINGLELINE,
                        )
                    elif hb.action == "confirm_ai":
                        is_hover = self._hover_key == ("confirm_ai", None)
                        self._draw_rounded(
                            hdc,
                            hb.rect,
                            self._br_primary_hover if is_hover else self._br_primary,
                            8,
                        )
                        self._draw_text(
                            hdc,
                            "用于 AI 输入",
                            hb.rect,
                            self._font_btn_bold,
                            _rgb(255, 255, 255),
                            _DT_CENTER | _DT_VCENTER | _DT_SINGLELINE,
                        )
                    elif hb.action == "keep_original":
                        is_hover = self._hover_key == ("keep_original", None)
                        self._draw_rounded(
                            hdc,
                            hb.rect,
                            self._br_secondary_hover if is_hover else self._br_secondary,
                            8,
                        )
                        self._draw_text(
                            hdc,
                            "不用于 AI 输入",
                            hb.rect,
                            self._font_btn,
                            _rgb(230, 237, 243),
                            _DT_CENTER | _DT_VCENTER | _DT_SINGLELINE,
                        )
            finally:
                _user32.EndPaint(hwnd, ctypes.byref(ps))

        def _wnd_proc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == _WM_MOUSEACTIVATE:
                return _MA_NOACTIVATE
            if msg == _WM_ERASEBKGND:
                return 1
            if msg == _WM_PAINT:
                self._paint(hwnd)
                return 0
            if msg == _WM_MOUSEMOVE:
                x, y = _unpack_lparam_xy(lparam)
                hb = self._hit_test(x, y)
                new_key = (hb.action, hb.preset) if hb else None
                _user32.SetCursor(self._cursor_hand if hb else self._cursor_arrow)
                if new_key != self._hover_key:
                    self._hover_key = new_key
                    _user32.InvalidateRect(hwnd, None, False)
                return 0
            if msg == _WM_LBUTTONDOWN:
                x, y = _unpack_lparam_xy(lparam)
                hb = self._hit_test(x, y)
                self._pressed_key = (hb.action, hb.preset) if hb else None
                return 0
            if msg == _WM_LBUTTONUP:
                x, y = _unpack_lparam_xy(lparam)
                hb = self._hit_test(x, y)
                pressed = self._pressed_key
                self._pressed_key = None
                if hb is not None and pressed == (hb.action, hb.preset):
                    self._handle_action(hb)
                return 0
            if msg == WM_APP_WAKE:
                if self._on_wake is not None:
                    self._on_wake()
                return 0
            if msg == _WM_TIMER and wparam == _TICK_TIMER_ID:
                if self._on_tick is not None:
                    self._on_tick()
                return 0
            if msg == _WM_DESTROY:
                return 0
            return int(_user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        def destroy(self) -> None:
            """Release timer, Win32 window, window class, and all GDI objects."""
            if self._destroyed:
                return
            self._destroyed = True
            self._visible = False
            self._active_capture_id = None
            hwnd = self._hwnd
            self._hwnd = None
            if hwnd:
                if self._timer_installed:
                    _user32.KillTimer(hwnd, _TICK_TIMER_ID)
                    self._timer_installed = False
                _user32.DestroyWindow(hwnd)
            if self._registered:
                _user32.UnregisterClassW(self._class_name, self._hinstance)
                self._registered = False
            for handle in self._resources:
                if handle:
                    _gdi32.DeleteObject(handle)
            self._resources.clear()

else:

    class PopupWindow:  # pragma: no cover - non-Windows placeholder
        """Stub raising clearly on non-Windows platforms."""

        def __init__(self, *args: object, **kwargs: object) -> None:
            raise NotImplementedError("PopupWindow requires Windows")
