"""Unit tests for CaptureStateMachine, LatestTaskWorker, and fail-safe write-back."""

from __future__ import annotations

import threading
import time

from PIL import Image

from clipslim_ai.app import ClipSlimApp, LatestTaskWorker, ResizeTask
from clipslim_ai.clipboard_formats import ClipboardError
from clipslim_ai.image_resize import compute_image_hash, compute_signature
from clipslim_ai.image_rules import evaluate_image_rules
from clipslim_ai.settings import AppSettings
from clipslim_ai.state_machine import CaptureAction, CaptureStateMachine


class FakeClipboard:
    """In-memory ClipboardBackend for deterministic state/worker tests."""

    def __init__(self) -> None:
        self.seq = 1
        self.image: Image.Image | None = None
        self.writes: list[Image.Image] = []
        self.fail_on_write = False

    def get_sequence_number(self) -> int:
        return self.seq

    def set_external_image(self, image: Image.Image) -> int:
        self.seq += 1
        self.image = image.copy()
        return self.seq

    def read_image(self) -> tuple[int, Image.Image | None]:
        return (self.seq, self.image.copy() if self.image is not None else None)

    def write_image(self, image: Image.Image, expected_sequence: int | None = None) -> int:
        if expected_sequence is not None and self.seq != expected_sequence:
            raise ClipboardError("Sequence mismatch")
        if self.fail_on_write:
            raise ClipboardError("Simulated write failure")
        self.seq += 1
        self.image = image.copy()
        self.writes.append(image.copy())
        return self.seq


def _solid(size: tuple[int, int], color: tuple[int, int, int, int]) -> Image.Image:
    return Image.new("RGBA", size, color)


def test_duplicate_hash_does_not_reprompt() -> None:
    sm = CaptureStateMachine()
    img = _solid((2560, 1440), (10, 20, 30, 255))
    ev1 = sm.on_clipboard_image(10, img)
    assert ev1.action is CaptureAction.SHOW_POPUP

    ev2 = sm.on_clipboard_image(11, img.copy())
    assert ev2.action is CaptureAction.IGNORE_DUPLICATE


def test_self_write_guards_prevent_infinite_loop() -> None:
    sm = CaptureStateMachine()
    src = _solid((2560, 1440), (15, 25, 35, 255))
    ev = sm.on_clipboard_image(1, src)
    assert ev.action is CaptureAction.SHOW_POPUP and ev.record is not None

    resized = _solid((1280, 720), (15, 25, 35, 255))
    out_sig = compute_signature(resized)

    # Layer 1: internal_write_guard flag blocks update.
    with sm.internal_write_guard():
        blocked_flag = sm.on_clipboard_image(2, _solid((2560, 1440), (99, 0, 0, 255)))
        assert blocked_flag.action is CaptureAction.IGNORE_SELF_WRITE

    sm.record_write_complete(ev.record.capture_id, 2, out_sig)

    # Layer 2: matching sequence number blocked even outside write guard.
    assert sm.should_ignore_sequence_early(2) is True
    assert sm.on_clipboard_image(2, src).action is CaptureAction.IGNORE_SELF_WRITE

    # Layer 3: matching output pixel signature blocked even if sequence incremented.
    assert sm.on_clipboard_image(3, resized).action is CaptureAction.IGNORE_SELF_WRITE


def test_rapid_two_captures_latest_wins_and_stale_click_rejected() -> None:
    sm = CaptureStateMachine()
    img1 = _solid((2560, 1440), (200, 10, 10, 255))
    img2 = _solid((3840, 2160), (10, 200, 10, 255))

    ev1 = sm.on_clipboard_image(10, img1)
    assert ev1.action is CaptureAction.SHOW_POPUP and ev1.record is not None

    ev2 = sm.on_clipboard_image(11, img2)
    assert ev2.action is CaptureAction.SHOW_POPUP and ev2.record is not None
    assert ev2.invalidated_previous is True
    assert ev2.record.capture_id != ev1.record.capture_id

    # Clicking old capture 1 must fail validation against current clipboard state.
    assert sm.validate_click(ev1.record.capture_id, 11, compute_image_hash(img2)) is None
    assert sm.validate_click(ev1.record.capture_id, 10, compute_image_hash(img1)) is None

    # Validating capture 2 against matching sequence and hash succeeds.
    validated = sm.validate_click(ev2.record.capture_id, 11, compute_image_hash(img2))
    assert validated is not None
    assert validated.capture_id == ev2.record.capture_id


def test_latest_task_worker_drops_stale_queued_tasks() -> None:
    started = threading.Event()
    release = threading.Event()
    seen: list[int] = []

    def handler(task: ResizeTask) -> None:
        seen.append(task.capture_id)
        if task.capture_id == 1:
            started.set()
            release.wait(timeout=2.0)

    worker = LatestTaskWorker(handler)
    worker.start()
    try:
        worker.submit(ResizeTask(capture_id=1, preset="balanced"))
        assert started.wait(timeout=2.0)
        worker.submit(ResizeTask(capture_id=2, preset="balanced"))
        worker.submit(ResizeTask(capture_id=3, preset="balanced"))
        release.set()
        time.sleep(0.1)
    finally:
        worker.stop()

    assert seen == [1, 3]
    assert worker.dropped_count == 1


def test_app_write_failure_preserves_original_clipboard() -> None:
    cb = FakeClipboard()
    original = _solid((2560, 1440), (40, 80, 120, 255))
    seq = cb.set_external_image(original)
    cb.fail_on_write = True

    app = ClipSlimApp(settings=AppSettings(), clipboard=cb)
    app.handle_clipboard_update(seq)
    record = app.state_machine.active_capture
    assert record is not None

    app._process_resize_task(ResizeTask(capture_id=record.capture_id, preset="balanced"))
    assert cb.writes == []
    assert cb.seq == seq
    assert cb.image is not None and cb.image.size == (2560, 1440)


def test_already_processed_image_is_ignored() -> None:
    cb = FakeClipboard()
    original = _solid((2560, 1440), (50, 90, 130, 255))
    seq = cb.set_external_image(original)
    app = ClipSlimApp(settings=AppSettings(), clipboard=cb)
    app.handle_clipboard_update(seq)
    record = app.state_machine.active_capture
    assert record is not None

    app._process_resize_task(ResizeTask(capture_id=record.capture_id, preset="balanced"))
    assert len(cb.writes) == 1
    assert cb.writes[0].size == (1280, 720)

    # Even if another app re-copies the exact processed image later, it is skipped.
    processed = cb.writes[0].copy()
    seq_other = cb.set_external_image(_solid((2560, 1440), (200, 100, 50, 255)))
    app.handle_clipboard_update(seq_other)
    seq_re = cb.set_external_image(processed)
    ev = app.state_machine.on_clipboard_image(seq_re, processed)
    assert ev.action in (CaptureAction.IGNORE_PROCESSED, CaptureAction.IGNORE_SELF_WRITE)
    assert evaluate_image_rules(*processed.size).should_popup is False
