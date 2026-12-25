"""Unit tests for Lanczos resizing, RGBA preservation, gentle sharpen, and hashing."""

from __future__ import annotations

from PIL import Image, ImageDraw

from clipslim_ai.image_resize import (
    compute_image_hash,
    compute_signature,
    ensure_rgba,
    has_effective_transparency,
    resize_for_ai,
)
from clipslim_ai.image_rules import RuleCategory, evaluate_image_rules, ResizePlan
from clipslim_ai.settings import AppSettings


def _make_text_like_rgba(size: tuple[int, int]) -> Image.Image:
    img = Image.new("RGBA", size, (255, 255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle((100, 100, size[0] - 100, size[1] - 100), fill=(24, 32, 48, 255))
    draw.rectangle((200, 200, 500, 260), fill=(240, 244, 250, 255))
    return img


def test_resize_2560x1440_to_1280x720() -> None:
    img = _make_text_like_rgba((2560, 1440))
    plan = evaluate_image_rules(*img.size)
    out = resize_for_ai(img, plan)
    assert out.size == (1280, 720)
    assert out.mode == "RGBA"


def test_resize_never_upscales() -> None:
    img = Image.new("RGBA", (800, 600), (10, 20, 30, 255))
    fake_plan = ResizePlan(
        original_size=(800, 600),
        target_size=(2000, 1500),
        category=RuleCategory.STANDARD,
        should_popup=True,
        scale_factor=2.5,
        preset="balanced",
    )
    out = resize_for_ai(img, fake_plan)
    assert out.size == (800, 600)


def test_rgba_transparency_preserved_and_opaque_gets_alpha_255() -> None:
    transparent = Image.new("RGBA", (2560, 1440), (0, 0, 0, 0))
    draw = ImageDraw.Draw(transparent)
    draw.rectangle((400, 400, 1200, 1000), fill=(30, 120, 220, 128))
    draw.rectangle((1400, 400, 2000, 1000), fill=(200, 60, 40, 255))

    assert has_effective_transparency(transparent) is True
    plan = evaluate_image_rules(*transparent.size)
    out = resize_for_ai(transparent, plan, settings=AppSettings(enable_sharpen=True))
    assert out.mode == "RGBA"
    assert out.size == (1280, 720)
    assert out.getpixel((5, 5))[3] == 0
    assert 120 <= out.getpixel((400, 350))[3] <= 136
    assert out.getpixel((850, 350))[3] == 255

    opaque_rgb = Image.new("RGB", (100, 100), (50, 60, 70))
    rgba, eff = ensure_rgba(opaque_rgb)
    assert eff is False
    assert rgba.mode == "RGBA"
    assert rgba.getpixel((0, 0)) == (50, 60, 70, 255)


def test_sharpen_does_not_bleed_halos_into_transparent_region() -> None:
    img = Image.new("RGBA", (2000, 1000), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rectangle((600, 300, 1400, 700), fill=(255, 255, 255, 255))
    plan = evaluate_image_rules(*img.size)
    out = resize_for_ai(img, plan, settings=AppSettings(enable_sharpen=True))
    assert out.getpixel((10, 10)) == (0, 0, 0, 0)


def test_signature_and_hash_are_deterministic() -> None:
    img_a = Image.new("RGB", (64, 64), (12, 34, 56))
    img_b = img_a.convert("RGBA")
    img_c = Image.new("RGB", (64, 64), (12, 34, 57))
    assert compute_image_hash(img_a) == compute_image_hash(img_b)
    assert compute_image_hash(img_a) != compute_image_hash(img_c)
    sig = compute_signature(img_a)
    assert sig.width == 64 and sig.height == 64
    assert sig.has_effective_alpha is False
