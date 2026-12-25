"""Unit tests for ClipSlim-AI image sizing rules."""

from __future__ import annotations

import pytest

from clipslim_ai.image_rules import RuleCategory, evaluate_image_rules
from clipslim_ai.settings import AppSettings


def test_2560x1440_balanced_to_1280x720() -> None:
    plan = evaluate_image_rules(2560, 1440)
    assert plan.should_popup is True
    assert plan.category is RuleCategory.STANDARD
    assert plan.target_size == (1280, 720)


def test_3840x2160_balanced_to_1280x720() -> None:
    plan = evaluate_image_rules(3840, 2160)
    assert plan.should_popup is True
    assert plan.category is RuleCategory.STANDARD
    assert plan.target_size == (1280, 720)


def test_small_images_never_upscale_or_popup() -> None:
    tiny = evaluate_image_rules(640, 480)
    assert tiny.should_popup is False
    assert tiny.category is RuleCategory.IGNORE_TINY
    assert tiny.target_size == (640, 480)

    smaller = evaluate_image_rules(320, 240)
    assert smaller.should_popup is False
    assert smaller.category is RuleCategory.IGNORE_TINY
    assert smaller.target_size == (320, 240)


def test_1280x720_skips_popup() -> None:
    plan = evaluate_image_rules(1280, 720)
    assert plan.should_popup is False
    assert plan.category is RuleCategory.SKIP_SMALL
    assert plan.target_size == (1280, 720)


def test_1600x900_enters_popup() -> None:
    plan = evaluate_image_rules(1600, 900)
    assert plan.should_popup is True
    assert plan.category is RuleCategory.STANDARD
    assert plan.target_size == (1280, 720)


def test_presets_economy_fidelity_and_original() -> None:
    econ = evaluate_image_rules(2560, 1440, preset_override="economy")
    assert econ.should_popup is True
    assert econ.target_size[0] <= 1080
    assert econ.target_size[0] * econ.target_size[1] <= 1_200_000

    fid = evaluate_image_rules(2560, 1440, preset_override="fidelity")
    assert fid.should_popup is True
    assert fid.target_size[0] == 1568
    assert fid.target_size[1] == 882

    orig = evaluate_image_rules(2560, 1440, preset_override="original")
    assert orig.should_popup is True
    assert orig.category is RuleCategory.ORIGINAL_PRESET
    assert orig.target_size == (2560, 1440)


def test_3440x1440_ultrawide_preserves_short_edge() -> None:
    plan = evaluate_image_rules(3440, 1440)
    assert plan.should_popup is True
    assert plan.category is RuleCategory.ULTRAWIDE
    assert plan.target_size == (1720, 720)
    assert plan.target_size[1] >= 720
    assert plan.target_size[0] <= 1920
    assert plan.notice is not None


def test_extreme_ultrawide_preserves_readability() -> None:
    plan = evaluate_image_rules(5120, 1440)
    assert plan.should_popup is True
    assert plan.category is RuleCategory.EXTREME_PRESERVED
    assert plan.target_size == (2560, 720)
    assert plan.tile_hint is not None
    assert plan.tile_hint.recommended is True
    assert 48 <= plan.tile_hint.overlap_px <= 64
    assert plan.notice is not None


def test_tall_screenshots_are_not_crushed() -> None:
    tall = evaluate_image_rules(1200, 5000)
    assert tall.should_popup is True
    assert tall.category is RuleCategory.EXTREME_PRESERVED
    assert tall.target_size == (1200, 5000)
    assert tall.tile_hint is not None and tall.tile_hint.recommended is True

    wide_tall = evaluate_image_rules(2560, 6000)
    assert wide_tall.should_popup is True
    assert wide_tall.category is RuleCategory.EXTREME_PRESERVED
    assert wide_tall.target_size == (1280, 3000)
    assert wide_tall.notice is not None


def test_invalid_dimensions_raise() -> None:
    with pytest.raises(ValueError):
        evaluate_image_rules(0, 100, AppSettings())
    with pytest.raises(ValueError):
        evaluate_image_rules(100, -5, AppSettings())
