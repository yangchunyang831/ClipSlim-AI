"""Configuration models and typed defaults for ClipSlim-AI."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

PresetName = Literal["economy", "balanced", "fidelity", "original"]


@dataclass(frozen=True, slots=True)
class PresetSpec:
    """Dimension and pixel-area budget for a named scaling preset."""

    name: PresetName
    max_long_edge: int | None
    max_area: int | None
    label: str


PRESETS: dict[PresetName, PresetSpec] = {
    "economy": PresetSpec(
        name="economy",
        max_long_edge=1080,
        max_area=1_200_000,
        label="economy (1080px / 1.2MP)",
    ),
    "balanced": PresetSpec(
        name="balanced",
        max_long_edge=1280,
        max_area=1_600_000,
        label="balanced (1280px / 1.6MP)",
    ),
    "fidelity": PresetSpec(
        name="fidelity",
        max_long_edge=1568,
        max_area=2_500_000,
        label="fidelity (1568px / 2.5MP)",
    ),
    "original": PresetSpec(
        name="original",
        max_long_edge=None,
        max_area=None,
        label="original (不缩放)",
    ),
}

DEFAULT_PRESET: PresetName = "balanced"


@dataclass(frozen=True, slots=True)
class AppSettings:
    """User-configurable thresholds and processing behavior."""

    preset: PresetName = DEFAULT_PRESET

    # Tiny images at or below 640x480 are ignored immediately.
    ignore_max_width: int = 640
    ignore_max_height: int = 480
    ignore_max_area: int = 640 * 480

    # Small screenshots within this envelope do not trigger the popup.
    skip_max_long_edge: int = 1280
    skip_max_area: int = 1_600_000

    # Ultrawide readability protection (aspect ratio 2..3).
    ultrawide_ratio_min: float = 2.0
    ultrawide_ratio_max: float = 3.0
    ultrawide_min_short_edge: int = 720
    ultrawide_max_long_edge: int = 1920

    # Extreme aspect ratio or very tall screenshot protection.
    extreme_ratio_threshold: float = 3.0
    extreme_height_threshold: int = 3000

    # Clipboard update coalescing window (milliseconds).
    debounce_ms: int = 150

    # Gentle post-Lanczos RGB-only unsharp mask to keep UI text crisp without halos.
    enable_sharpen: bool = True
    sharpen_radius: float = 0.6
    sharpen_percent: int = 35
    sharpen_threshold: int = 3

    # Skip re-processing images matching already handled pixel hashes.
    skip_already_processed: bool = True

    # Reserved metadata for future tile-mode splitting (48-64 px overlap).
    tile_overlap_px: int = 56
    processed_hash_history: int = 64

    def get_preset_spec(self, preset_override: PresetName | None = None) -> PresetSpec:
        """Resolve a preset spec, validating the preset name."""
        key = preset_override if preset_override is not None else self.preset
        if key not in PRESETS:
            raise ValueError(f"Unknown preset: {key!r}")
        return PRESETS[key]
