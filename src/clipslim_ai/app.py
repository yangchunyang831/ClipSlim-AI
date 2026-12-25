"""Application coordinator wiring clipboard listener, worker, state machine, and Win32 UI."""

from __future__ import annotations

import argparse
import logging
import queue
import signal
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from clipslim_ai.clipboard_formats import (
    ClipboardBackend,
    StaleClipboardError,
    WindowsClipboardBackend,
)
from clipslim_ai.clipboard_listener import WindowsClipboardListener
from clipslim_ai.image_resize import compute_image_hash, compute_signature, resize_for_ai
from clipslim_ai.image_rules import ResizePlan, evaluate_image_rules
from clipslim_ai.popup_window import PopupWindow
from clipslim_ai.settings import PRESETS, AppSettings, PresetName
from clipslim_ai.state_machine import CaptureAction, CaptureStateMachine

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ResizeTask:
    """Single-slot background task representing the latest confirmed capture."""

    capture_id: int
    preset: PresetName


@dataclass(frozen=True, slots=True)
class _UiEvent:
    kind: Literal["show", "hide", "quit"]
    capture_id: int | None = None
    plan: ResizePlan | None = None


class LatestTaskWorker:
    """Background worker that retains only the newest pending resize task."""

    def __init__(self, handler: Callable[[ResizeTask], None]) -> None:
        self._handler = handler
        self._condition = threading.Condition()
        self._pending: ResizeTask | None = None
        self._stop_flag = False
        self._thread: threading.Thread | None = None
        self.dropped_count = 0

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_flag = False
        self._thread = threading.Thread(
            target=self._run,
            name="ClipSlim-ResizeWorker",
            daemon=True,
        )
        self._thread.start()

    def submit(self, task: ResizeTask) -> None:
        """Enqueue *task*, dropping any older unstarted task."""
        with self._condition:
            if self._stop_flag:
                return
            if self._pending is not None:
                self.dropped_count += 1
            self._pending = task
            self._condition.notify()

    def stop(self, timeout_s: float = 3.0) -> None:
        with self._condition:
            self._stop_flag = True
            self._pending = None
            self._condition.notify_all()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout_s)
        self._thread = None

    def _run(self) -> None:
        while True:
            with self._condition:
                while self._pending is None and not self._stop_flag:
                    self._condition.wait()
                if self._stop_flag:
                    return
                task = self._pending
                self._pending = None
            if task is not None:
                try:
                    self._handler(task)
                except Exception:
                    logger.exception("Unhandled error while processing resize task %s", task.capture_id)


class ClipSlimApp:
    """Main desktop coordinator owning the Win32 listener, worker, and non-activating popup."""

    def __init__(
        self,
        settings: AppSettings | None = None,
        clipboard: ClipboardBackend | None = None,
        listener_factory: Callable[[Callable[[int], None], int], WindowsClipboardListener] | None = None,
        duration_s: float | None = None,
    ) -> None:
        self._settings = settings or AppSettings()
        self._clipboard = clipboard or WindowsClipboardBackend()
        self._state = CaptureStateMachine(self._settings)
        self._ui_queue: queue.Queue[_UiEvent] = queue.Queue()
        self._worker = LatestTaskWorker(self._process_resize_task)
        self._listener_factory = listener_factory or (
            lambda cb, debounce_ms: WindowsClipboardListener(cb, debounce_ms=debounce_ms)
        )
        self._listener: WindowsClipboardListener | None = None
        self._duration_s = duration_s
        self._deadline: float | None = None
        self._stopped = False
        self._quit_posted = False
        self._popup: PopupWindow | None = None

    @property
    def state_machine(self) -> CaptureStateMachine:
        return self._state

    @property
    def popup(self) -> PopupWindow | None:
        return self._popup

    def _enqueue_ui(self, event: _UiEvent) -> None:
        self._ui_queue.put(event)
        if self._popup is not None:
            self._popup.notify_wake()

    def handle_clipboard_update(self, sequence: int) -> None:
        """Process a debounced clipboard update notification safely off the UI thread."""
        if self._state.should_ignore_sequence_early(sequence):
            return
        try:
            current_seq, image = self._clipboard.read_image()
        except Exception:
            logger.warning("Failed to read clipboard image for sequence %s", sequence)
            return

        if image is None:
            if self._state.on_non_image_clipboard_change(current_seq):
                self._enqueue_ui(_UiEvent(kind="hide"))
            return

        event = self._state.on_clipboard_image(current_seq, image)
        if event.action == CaptureAction.SHOW_POPUP and event.record and event.plan:
            logger.info(
                "Prompting capture_id=%s size=%sx%s -> %sx%s (%s)",
                event.record.capture_id,
                event.plan.original_size[0],
                event.plan.original_size[1],
                event.plan.target_size[0],
                event.plan.target_size[1],
                event.plan.category,
            )
            self._enqueue_ui(
                _UiEvent(kind="show", capture_id=event.record.capture_id, plan=event.plan)
            )
        elif event.invalidated_previous:
            self._enqueue_ui(_UiEvent(kind="hide"))

    def confirm_capture(self, capture_id: int, preset: PresetName | None = None) -> None:
        """Schedule resizing and write-back for *capture_id* on the background worker."""
        chosen_preset = preset if preset is not None else self._settings.preset
        self._worker.submit(ResizeTask(capture_id=capture_id, preset=chosen_preset))

    def dismiss_capture(self, capture_id: int) -> None:
        """Keep the original clipboard image and clear the active capture."""
        self._state.dismiss_keep_original(capture_id)
        logger.info("Dismissed capture_id=%s (kept original)", capture_id)

    def _process_resize_task(self, task: ResizeTask) -> None:
        """Validate clipboard freshness, resize locally, and write back fail-safely."""
        try:
            cur_seq, cur_img = self._clipboard.read_image()
        except Exception:
            logger.warning("Could not re-read clipboard before writing capture_id=%s", task.capture_id)
            return

        cur_hash = compute_image_hash(cur_img) if cur_img is not None else None
        record = self._state.validate_click(task.capture_id, cur_seq, cur_hash)
        if record is None:
            logger.info("Dropped stale click for capture_id=%s (seq=%s)", task.capture_id, cur_seq)
            return

        plan = evaluate_image_rules(
            record.signature.width,
            record.signature.height,
            settings=self._settings,
            preset_override=task.preset,
        )
        if task.preset == "original":
            self._state.dismiss_keep_original(record.capture_id)
            return
        if plan.target_size == (record.signature.width, record.signature.height):
            self._state.dismiss_keep_original(record.capture_id)
            return

        try:
            resized = resize_for_ai(record.image, plan, settings=self._settings)
            output_sig = compute_signature(resized)
        except Exception:
            logger.exception(
                "Resize failed for capture_id=%s; keeping original clipboard intact",
                record.capture_id,
            )
            self._state.dismiss_keep_original(record.capture_id)
            return

        if self._clipboard.get_sequence_number() != record.clipboard_sequence:
            logger.info(
                "Clipboard changed before write-back for capture_id=%s; aborting",
                record.capture_id,
            )
            self._state.dismiss_keep_original(record.capture_id)
            return

        try:
            with self._state.internal_write_guard():
                written_seq = self._clipboard.write_image(
                    resized,
                    expected_sequence=record.clipboard_sequence,
                )
            self._state.record_write_complete(record.capture_id, written_seq, output_sig)
            logger.info(
                "Wrote AI-ready image for capture_id=%s size=%sx%s seq=%s",
                record.capture_id,
                output_sig.width,
                output_sig.height,
                written_seq,
            )
        except StaleClipboardError:
            logger.info(
                "Stale clipboard sequence during write-back for capture_id=%s; aborted",
                record.capture_id,
            )
            self._state.dismiss_keep_original(record.capture_id)
        except Exception:
            logger.exception(
                "Clipboard write failed for capture_id=%s; keeping original clipboard intact",
                record.capture_id,
            )
            self._state.dismiss_keep_original(record.capture_id)

    def _drain_ui_queue(self) -> None:
        if self._stopped:
            return
        while True:
            try:
                event = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            if event.kind == "show" and self._popup and event.capture_id is not None and event.plan:
                self._popup.show_or_replace(event.capture_id, event.plan)
            elif event.kind == "hide" and self._popup:
                self._popup.hide()
            elif event.kind == "quit":
                self.request_stop()
                return

    def _on_tick(self) -> None:
        self._drain_ui_queue()
        if not self._stopped and self._deadline is not None and time.monotonic() >= self._deadline:
            self.request_stop()

    def request_stop(self) -> None:
        """Stop listener and worker, destroy popup, and exit the Win32 message loop."""
        if self._stopped:
            return
        self._stopped = True
        if self._listener is not None:
            self._listener.stop()
        self._worker.stop()
        if self._popup is not None:
            self._popup.destroy()
            self._popup = None
        if sys.platform == "win32" and not self._quit_posted:
            import ctypes

            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.PostQuitMessage(0)
            self._quit_posted = True

    def run(self) -> int:
        """Run the native Win32 message loop until quit signal or duration expiry."""
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
        ]
        user32.GetMessageW.restype = wintypes.BOOL
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.TranslateMessage.restype = wintypes.BOOL
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.restype = ctypes.c_ssize_t

        self._stopped = False
        self._quit_posted = False
        self._deadline = (
            time.monotonic() + self._duration_s
            if self._duration_s is not None and self._duration_s > 0
            else None
        )

        self._popup = PopupWindow(
            settings=self._settings,
            on_confirm_ai=self.confirm_capture,
            on_keep_original=self.dismiss_capture,
            on_quit=self.request_stop,
            on_wake=self._drain_ui_queue,
            on_tick=self._on_tick,
        )

        self._worker.start()
        self._listener = self._listener_factory(
            self.handle_clipboard_update,
            self._settings.debounce_ms,
        )
        self._listener.start()

        def _handle_signal(_sig: int, _frame: object) -> None:
            self._enqueue_ui(_UiEvent(kind="quit"))

        signal.signal(signal.SIGINT, _handle_signal)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, _handle_signal)

        logger.info(
            "ClipSlim-AI started (preset=%s, debounce=%sms)",
            self._settings.preset,
            self._settings.debounce_ms,
        )
        try:
            msg = wintypes.MSG()
            while True:
                res = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if res <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            self.request_stop()
        logger.info("ClipSlim-AI stopped cleanly")
        return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="clipslim-ai",
        description="Windows clipboard screenshot downscaler prompt for AI token savings.",
    )
    parser.add_argument(
        "--preset",
        choices=tuple(PRESETS.keys()),
        default="balanced",
        help="Default downscale preset (default: balanced).",
    )
    parser.add_argument(
        "--debounce-ms",
        type=int,
        default=150,
        help="Clipboard update debounce window in milliseconds (default: 150).",
    )
    parser.add_argument(
        "--no-sharpen",
        action="store_true",
        help="Disable subtle RGB-only unsharp mask after Lanczos resizing.",
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=None,
        help="Optional runtime limit in seconds (useful for smoke tests).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for ClipSlim-AI."""
    if sys.platform != "win32":
        print("ClipSlim-AI currently requires Windows.", file=sys.stderr)
        return 1

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    args = _build_parser().parse_args(argv)
    settings = AppSettings(
        preset=args.preset,
        debounce_ms=max(0, args.debounce_ms),
        enable_sharpen=not args.no_sharpen,
    )
    app = ClipSlimApp(settings=settings, duration_s=args.duration)
    return app.run()
