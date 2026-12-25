"""Pure image sizing rules for standard, small, ultrawide, and tall screenshots."""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum

from clipslim_ai.settings import AppSettings, PresetName


class RuleCategory(StrEnum):
    """Classification returned by :func:`evaluate_image_rules`."""

    IGNORE_TINY = "ignore_tiny"
    SKIP_SMALL = "skip_small"
    STANDARD = "standard"
    ULTRAWIDE = "ultrawide"
    EXTREME_PRESERVED = "extreme_preserved"
    ORIGINAL_PRESET = "original_preset"


@dataclass(frozen=True, slots=True)
class TileModeHint:
    """Reserved hint metadata for future overlapping tile splitting."""

    recommended: bool
    overlap_px: int = 56


@dataclass(frozen=True, slots=True)
class ResizePlan:
    """Immutable decision describing whether to prompt and how to resize."""

    original_size: tuple[int, int]
    target_size: tuple[int, int]
    category: RuleCategory
    should_popup: bool
    scale_factor: float
    preset: PresetName
    notice: str | None = None
    tile_hint: TileModeHint | None = None


def _scaled_dimensions(width: int, height: int, scale: float) -> tuple[int, int]:
    """Apply a clamped scale factor in ``(0, 1]`` without ever upscaling."""
    clamped = min(1.0, max(0.0, scale))
    if clamped >= 1.0:
        return (width, height)
    new_w = min(width, max(1, round(width * clamped)))
    new_h = min(height, max(1, round(height * clamped)))
    return (new_w, new_h)


def evaluate_image_rules(
    width: int,
    height: int,
    settings: AppSettings | None = None,
    preset_override: PresetName | None = None,
) -> ResizePlan:
    """Compute the popup eligibility and target dimensions for an image size.

    Never upscales images and protects readability on ultrawide and very tall
    captures instead of crushing them to an unreadable strip.
    """
    if width <= 0 or height <= 0:
        raise ValueError(f"Image dimensions must be positive, got {width}x{height}")

    cfg = settings or AppSettings()
    spec = cfg.get_preset_spec(preset_override)
    active_preset = spec.name

    long_edge = max(width, height)
    area = width * height
    wh_ratio = width / height
    hw_ratio = height / width

    # Rule A: Ignore tiny icons/thumbnails at or below 640x480.
    fits_tiny_box = (
        (width <= cfg.ignore_max_width and height <= cfg.ignore_max_height)
        or (width <= cfg.ignore_max_height and height <= cfg.ignore_max_width)
    )
    if fits_tiny_box or area <= cfg.ignore_max_area:
        return ResizePlan(
            original_size=(width, height),
            target_size=(width, height),
            category=RuleCategory.IGNORE_TINY,
            should_popup=False,
            scale_factor=1.0,
            preset=active_preset,
        )

    # Rule B: Skip screenshots already within the balanced small envelope.
    if long_edge <= cfg.skip_max_long_edge and area <= cfg.skip_max_area:
        return ResizePlan(
            original_size=(width, height),
            target_size=(width, height),
            category=RuleCategory.SKIP_SMALL,
            should_popup=False,
            scale_factor=1.0,
            preset=active_preset,
        )

    # Rule C: Explicit original preset keeps full dimensions.
    if active_preset == "original" or spec.max_long_edge is None or spec.max_area is None:
        return ResizePlan(
            original_size=(width, height),
            target_size=(width, height),
            category=RuleCategory.ORIGINAL_PRESET,
            should_popup=True,
            scale_factor=1.0,
            preset=active_preset,
            notice="原图档位：保持原分辨率不缩放",
        )

    # Rule D: Extreme tall or extreme ultrawide screenshots prioritize readability.
    is_tall_extreme = height > cfg.extreme_height_threshold or hw_ratio > cfg.extreme_ratio_threshold
    is_wide_extreme = wh_ratio > cfg.extreme_ratio_threshold
    if is_tall_extreme or is_wide_extreme:
        if is_tall_extreme:
            scale = min(1.0, spec.max_long_edge / width)
            notice = "超长截图：已优先保留可读宽度"
        else:
            scale = min(1.0, cfg.ultrawide_min_short_edge / height)
            notice = "超宽截图：已优先保留可读高度"
        target = _scaled_dimensions(width, height, scale)
        actual_scale = target[0] / width
        return ResizePlan(
            original_size=(width, height),
            target_size=target,
            category=RuleCategory.EXTREME_PRESERVED,
            should_popup=True,
            scale_factor=actual_scale,
            preset=active_preset,
            notice=notice,
            tile_hint=TileModeHint(recommended=True, overlap_px=cfg.tile_overlap_px),
        )

    # Rule E: Ultrawide screenshots (2 < w/h <= 3) preserve short edge >= 720px up to 1920px wide.
    if cfg.ultrawide_ratio_min < wh_ratio <= cfg.ultrawide_ratio_max:
        scale_base = min(1.0, spec.max_long_edge / long_edge, math.sqrt(spec.max_area / area))
        scale_short = min(1.0, cfg.ultrawide_min_short_edge / height)
        allowed_long = max(spec.max_long_edge, cfg.ultrawide_max_long_edge)
        scale_cap = min(1.0, allowed_long / width)
        scale = min(scale_cap, max(scale_base, scale_short))
        target = _scaled_dimensions(width, height, scale)
        if target == (width, height):
            return ResizePlan(
                original_size=(width, height),
                target_size=target,
                category=RuleCategory.SKIP_SMALL,
                should_popup=False,
                scale_factor=1.0,
                preset=active_preset,
            )
        return ResizePlan(
            original_size=(width, height),
            target_size=target,
            category=RuleCategory.ULTRAWIDE,
            should_popup=True,
            scale_factor=target[0] / width,
            preset=active_preset,
            notice="超宽图：已按短边可读规则放宽长边",
        )

    # Rule F: Standard screenshots fit within both long-edge and pixel-area budgets.
    scale = min(1.0, spec.max_long_edge / long_edge, math.sqrt(spec.max_area / area))
    target = _scaled_dimensions(width, height, scale)
    if target == (width, height):
        return ResizePlan(
            original_size=(width, height),
            target_size=target,
            category=RuleCategory.SKIP_SMALL,
            should_popup=False,
            scale_factor=1.0,
            preset=active_preset,
        )
    return ResizePlan(
        original_size=(width, height),
        target_size=target,
        category=RuleCategory.STANDARD,
        should_popup=True,
        scale_factor=target[0] / width,
        preset=active_preset,
    )
