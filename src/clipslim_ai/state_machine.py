"""Thread-safe state machine enforcing latest-capture-wins and anti-loop guards."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum

from PIL import Image

from clipslim_ai.image_resize import ImageSignature, compute_signature
from clipslim_ai.image_rules import ResizePlan, evaluate_image_rules
from clipslim_ai.settings import AppSettings, PresetName


class CaptureAction(StrEnum):
    """Outcome emitted when a clipboard image notification is evaluated."""

    SHOW_POPUP = "show_popup"
    IGNORE_SELF_WRITE = "ignore_self_write"
    IGNORE_DUPLICATE = "ignore_duplicate"
    IGNORE_PROCESSED = "ignore_processed"
    SKIP_BY_RULE = "skip_by_rule"


@dataclass(frozen=True, slots=True)
class CaptureRecord:
    """Snapshot tied to a single clipboard screenshot prompt."""

    capture_id: int
    clipboard_sequence: int
    image_hash: str
    signature: ImageSignature
    image: Image.Image
    plan: ResizePlan
    captured_at: float


@dataclass(frozen=True, slots=True)
class CaptureEvent:
    """Result of processing a clipboard image update."""

    action: CaptureAction
    record: CaptureRecord | None = None
    plan: ResizePlan | None = None
    invalidated_previous: bool = False


class CaptureStateMachine:
    """Coordinates capture IDs, stale-click validation, and multi-layer self-write guards."""

    def __init__(self, settings: AppSettings | None = None) -> None:
        self._settings = settings or AppSettings()
        self._lock = threading.Lock()
        self._next_capture_id = 1
        self._active_capture: CaptureRecord | None = None
        self._internal_write_depth = 0
        self._last_written_sequence: int | None = None
        self._last_written_signature: ImageSignature | None = None
        self._last_observed_sequence: int | None = None
        self._last_observed_hash: str | None = None
        self._processed_hashes: OrderedDict[str, None] = OrderedDict()

    @property
    def settings(self) -> AppSettings:
        return self._settings

    @property
    def active_capture(self) -> CaptureRecord | None:
        with self._lock:
            return self._active_capture

    @contextmanager
    def internal_write_guard(self) -> Iterator[None]:
        """Mark the surrounding block as an internal clipboard write."""
        with self._lock:
            self._internal_write_depth += 1
        try:
            yield
        finally:
            with self._lock:
                self._internal_write_depth = max(0, self._internal_write_depth - 1)

    def should_ignore_sequence_early(self, sequence: int) -> bool:
        """Fast pre-check before reading image bytes from the clipboard."""
        with self._lock:
            if self._internal_write_depth > 0:
                return True
            if self._last_written_sequence is not None and sequence == self._last_written_sequence:
                return True
            if self._last_observed_sequence is not None and sequence == self._last_observed_sequence:
                return True
            return False

    def on_non_image_clipboard_change(self, sequence: int) -> bool:
        """Invalidate any open prompt when non-image content replaces the clipboard."""
        with self._lock:
            if self._internal_write_depth > 0:
                return False
            if self._active_capture is None:
                return False
            if sequence == self._active_capture.clipboard_sequence:
                return False
            self._active_capture = None
            self._last_observed_sequence = sequence
            self._last_observed_hash = None
            return True

    def on_clipboard_image(
        self,
        sequence: int,
        image: Image.Image,
        preset_override: PresetName | None = None,
    ) -> CaptureEvent:
        """Evaluate a newly observed clipboard image and update active state."""
        signature = compute_signature(image)
        plan = evaluate_image_rules(
            signature.width,
            signature.height,
            settings=self._settings,
            preset_override=preset_override,
        )

        with self._lock:
            # Multi-layer self-write protection (flag + sequence + signature).
            if self._internal_write_depth > 0:
                return CaptureEvent(action=CaptureAction.IGNORE_SELF_WRITE)
            if self._last_written_sequence is not None and sequence == self._last_written_sequence:
                return CaptureEvent(action=CaptureAction.IGNORE_SELF_WRITE)
            if self._last_written_signature is not None and signature == self._last_written_signature:
                self._last_observed_sequence = sequence
                self._last_observed_hash = signature.pixel_hash
                return CaptureEvent(action=CaptureAction.IGNORE_SELF_WRITE)

            if self._settings.skip_already_processed and signature.pixel_hash in self._processed_hashes:
                self._last_observed_sequence = sequence
                self._last_observed_hash = signature.pixel_hash
                return CaptureEvent(action=CaptureAction.IGNORE_PROCESSED)

            if self._last_observed_hash is not None and signature.pixel_hash == self._last_observed_hash:
                self._last_observed_sequence = sequence
                return CaptureEvent(action=CaptureAction.IGNORE_DUPLICATE)

            # A genuinely new image arrived: invalidate any previous prompt.
            invalidated_previous = self._active_capture is not None
            self._active_capture = None
            self._last_observed_sequence = sequence
            self._last_observed_hash = signature.pixel_hash

            if not plan.should_popup:
                return CaptureEvent(
                    action=CaptureAction.SKIP_BY_RULE,
                    plan=plan,
                    invalidated_previous=invalidated_previous,
                )

            capture_id = self._next_capture_id
            self._next_capture_id += 1
            record = CaptureRecord(
                capture_id=capture_id,
                clipboard_sequence=sequence,
                image_hash=signature.pixel_hash,
                signature=signature,
                image=image.copy(),
                plan=plan,
                captured_at=time.monotonic(),
            )
            self._active_capture = record
            return CaptureEvent(
                action=CaptureAction.SHOW_POPUP,
                record=record,
                plan=plan,
                invalidated_previous=invalidated_previous,
            )

    def validate_click(
        self,
        capture_id: int,
        current_sequence: int,
        current_hash: str | None,
    ) -> CaptureRecord | None:
        """Verify capture_id, clipboard sequence, and pixel hash before acting."""
        with self._lock:
            record = self._active_capture
            if record is None:
                return None
            if record.capture_id != capture_id:
                return None
            if current_sequence != record.clipboard_sequence:
                self._active_capture = None
                return None
            if current_hash is None or current_hash != record.image_hash:
                self._active_capture = None
                return None
            return record

    def dismiss_keep_original(self, capture_id: int) -> bool:
        """Close the active prompt for *capture_id* without altering the clipboard."""
        with self._lock:
            if self._active_capture is None or self._active_capture.capture_id != capture_id:
                return False
            self._active_capture = None
            return True

    def record_write_complete(
        self,
        capture_id: int,
        written_sequence: int,
        output_signature: ImageSignature,
    ) -> None:
        """Record an internal write so subsequent clipboard notifications are ignored."""
        with self._lock:
            if self._active_capture is not None and self._active_capture.capture_id == capture_id:
                self._active_capture = None
            self._last_written_sequence = written_sequence
            self._last_written_signature = output_signature
            self._last_observed_sequence = written_sequence
            self._last_observed_hash = output_signature.pixel_hash
            self._processed_hashes[output_signature.pixel_hash] = None
            self._processed_hashes.move_to_end(output_signature.pixel_hash)
            while len(self._processed_hashes) > self._settings.processed_hash_history:
                self._processed_hashes.popitem(last=False)

    def clear_active(self) -> None:
        """Clear any active prompt without marking images as processed."""
        with self._lock:
            self._active_capture = None
