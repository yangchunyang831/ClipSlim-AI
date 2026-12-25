"""Local Lanczos resizing, RGB-only gentle sharpening, RGBA handling, and hashing."""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass

from PIL import Image, ImageFilter

from clipslim_ai.image_rules import ResizePlan
from clipslim_ai.settings import AppSettings


@dataclass(frozen=True, slots=True)
class ImageSignature:
    """Compact fingerprint of an image used for deduplication and self-write guards."""

    width: int
    height: int
    mode: str
    has_effective_alpha: bool
    pixel_hash: str


def has_effective_transparency(image: Image.Image) -> bool:
    """Return True when the image contains any pixel with alpha < 255."""
    if image.mode in ("RGBA", "LA", "RGBa", "La"):
        alpha = image.getchannel("A")
        min_alpha, _max_alpha = alpha.getextrema()
        return min_alpha < 255
    if image.mode == "P" and "transparency" in image.info:
        rgba = image.convert("RGBA")
        min_alpha, _max_alpha = rgba.getchannel("A").getextrema()
        return min_alpha < 255
    return False


def ensure_rgba(image: Image.Image) -> tuple[Image.Image, bool]:
    """Normalize an image to RGBA without discarding real alpha channels.

    Opaque images receive an alpha channel filled with 255 rather than being
    forced to RGB.
    """
    effective_alpha = has_effective_transparency(image)
    if image.mode == "RGBA":
        return (image.copy(), effective_alpha)
    rgba = image.convert("RGBA")
    return (rgba, effective_alpha)


def compute_signature(image: Image.Image) -> ImageSignature:
    """Compute a deterministic pixel signature over normalized RGBA bytes."""
    rgba, effective_alpha = ensure_rgba(image)
    hasher = hashlib.blake2b(digest_size=16)
    hasher.update(struct.pack("<II", rgba.width, rgba.height))
    hasher.update(b"RGBA")
    hasher.update(rgba.tobytes())
    return ImageSignature(
        width=rgba.width,
        height=rgba.height,
        mode=image.mode,
        has_effective_alpha=effective_alpha,
        pixel_hash=hasher.hexdigest(),
    )


def compute_image_hash(image: Image.Image) -> str:
    """Return the hex pixel digest for an image."""
    return compute_signature(image).pixel_hash


def _apply_gentle_sharpen(rgba: Image.Image, settings: AppSettings) -> Image.Image:
    """Apply subtle UnsharpMask to RGB channels only to avoid alpha halos."""
    r, g, b, a = rgba.split()
    rgb = Image.merge("RGB", (r, g, b))
    sharpened = rgb.filter(
        ImageFilter.UnsharpMask(
            radius=settings.sharpen_radius,
            percent=settings.sharpen_percent,
            threshold=settings.sharpen_threshold,
        )
    )
    sharpened.putalpha(a)
    return sharpened


def resize_for_ai(
    image: Image.Image,
    plan: ResizePlan,
    settings: AppSettings | None = None,
) -> Image.Image:
    """Resize an image according to *plan* using Lanczos and optional RGB sharpening.

    Always returns an RGBA image and never upscales beyond ``image.size``.
    """
    cfg = settings or AppSettings()
    rgba, _effective_alpha = ensure_rgba(image)

    target_w = min(rgba.width, max(1, plan.target_size[0]))
    target_h = min(rgba.height, max(1, plan.target_size[1]))
    if (target_w, target_h) == rgba.size:
        return rgba

    resized = rgba.resize((target_w, target_h), Image.Resampling.LANCZOS)
    if cfg.enable_sharpen:
        resized = _apply_gentle_sharpen(resized, cfg)
    return resized
