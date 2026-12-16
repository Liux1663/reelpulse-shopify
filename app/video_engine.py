# -*- coding: utf-8 -*-
"""
Low-RAM 9:16 Vertical Product Reel Generator (Pillow + FFmpeg):
  - Generates agency-grade 720x1280 vertical MP4 reels in ~2-4 seconds
  - Runs strictly single-threaded (`-threads 1 -preset ultrafast`) to stay <180MB RAM inside 512MB Render containers
  - Supports 3 DTC templates: `luxury`, `viral_hook`, `promo`
  - Works seamlessly with real Shopify product images OR falls back to a crisp studio mockup card
"""
from __future__ import annotations

import io
import math
import subprocess
import tempfile
import textwrap
from pathlib import Path
from typing import Any

import httpx
from PIL import Image, ImageDraw, ImageFont, ImageOps

TEMPLATES: dict[str, dict[str, Any]] = {
    "luxury": {
        "name": "Luxury Editorial",
        "bg_top": (12, 14, 18),
        "bg_bot": (26, 22, 18),
        "accent": (212, 175, 55),
        "accent_fg": (17, 17, 17),
        "pill": "SIGNATURE EDITION",
        "default_hook": "Crafted to stop the scroll.",
    },
    "viral_hook": {
        "name": "TikTok / Reels Hook",
        "bg_top": (13, 17, 28),
        "bg_bot": (30, 16, 46),
        "accent": (16, 185, 129),
        "accent_fg": (255, 255, 255),
        "pill": "TRENDING NOW",
        "default_hook": "Wait until you see the details...",
    },
    "promo": {
        "name": "Conversion Drop Promo",
        "bg_top": (24, 14, 14),
        "bg_bot": (48, 18, 20),
        "accent": (249, 115, 22),
        "accent_fg": (255, 255, 255),
        "pill": "LIMITED DROP",
        "default_hook": "Upgrade your everyday routine.",
    },
}


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    candidates = [
        # Linux (Render Debian slim + fonts-dejavu-core)
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        # Windows local dev
        r"C:\Windows\Fonts\segoeuib.ttf" if bold else r"C:\Windows\Fonts\segoeui.ttf",
        r"C:\Windows\Fonts\arialbd.ttf" if bold else r"C:\Windows\Fonts\arial.ttf",
    ]
    for fp in candidates:
        if Path(fp).exists():
            return ImageFont.truetype(fp, size)
    return ImageFont.load_default()


def _gradient_canvas(w: int, h: int, top: tuple[int, int, int], bot: tuple[int, int, int]) -> Image.Image:
    img = Image.new("RGB", (w, h), top)
    draw = ImageDraw.Draw(img)
    for y in range(0, h, 2):
        t = y / max(1, h - 1)
        col = (
            int(top[0] * (1 - t) + bot[0] * t),
            int(top[1] * (1 - t) + bot[1] * t),
            int(top[2] * (1 - t) + bot[2] * t),
        )
        draw.line([(0, y), (w, y)], fill=col, width=2)
    return img


def _download_product_image(url: str) -> Image.Image | None:
    if not url or not url.startswith(("http://", "https://")):
        return None
    try:
        with httpx.Client(timeout=8.0, follow_redirects=True) as client:
            r = client.get(url)
            if r.status_code == 200 and len(r.content) < 12_000_000:
                return Image.open(io.BytesIO(r.content)).convert("RGB")
    except Exception:
        return None
    return None


def _draw_centered_wrapped(
    draw: ImageDraw.ImageDraw,
    text: str,
    y: int,
    w: int,
    font: ImageFont.FreeTypeFont,
    fill: tuple[int, int, int],
    max_chars: int = 24,
    line_gap: int = 12,
    max_lines: int = 3,
) -> int:
    lines = textwrap.wrap((text or "").strip(), width=max_chars)[:max_lines]
    cur_y = y
    for ln in lines:
        bbox = draw.textbbox((0, 0), ln, font=font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        draw.text(((w - tw) // 2, cur_y), ln, font=font, fill=fill)
        cur_y += th + line_gap
    return cur_y


def _draw_pill_centered(
    draw: ImageDraw.ImageDraw,
    text: str,
    y: int,
    w: int,
    font: ImageFont.FreeTypeFont,
    bg: tuple[int, int, int],
    fg: tuple[int, int, int],
    px: int = 26,
    py: int = 10,
) -> int:
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    bw = tw + px * 2
    bh = th + py * 2
    x0 = (w - bw) // 2
    draw.rounded_rectangle([x0, y, x0 + bw, y + bh], radius=bh // 2, fill=bg)
    draw.text((x0 + px, y + py - bbox[1]), text, font=font, fill=fg)
    return y + bh


def _paste_product_photo(
    canvas: Image.Image,
    photo: Image.Image | None,
    box: tuple[int, int, int, int],
    accent: tuple[int, int, int],
    fallback_title: str,
) -> None:
    x0, y0, x1, y1 = box
    bw, bh = x1 - x0, y1 - y0
    draw = ImageDraw.Draw(canvas)

    # Outer accent glow border
    draw.rounded_rectangle([x0 - 4, y0 - 4, x1 + 4, y1 + 4], radius=34, fill=accent)

    if photo is not None:
        fitted = ImageOps.fit(photo, (bw, bh), method=Image.Resampling.LANCZOS)
        mask = Image.new("L", (bw, bh), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, bw, bh], radius=30, fill=255)
        canvas.paste(fitted, (x0, y0), mask)
    else:
        # Clean studio product pedestal fallback (never fails even on imageless test store SKUs!)
        draw.rounded_rectangle([x0, y0, x1, y1], radius=30, fill=(28, 34, 46))
        cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
        draw.ellipse([cx - 140, cy - 140, cx + 140, cy + 140], fill=(40, 50, 68), outline=accent, width=4)
        # Geometric studio bottle/box silhouette
        draw.rounded_rectangle([cx - 64, cy - 88, cx + 64, cy + 88], radius=18, fill=(243, 244, 246))
        draw.rounded_rectangle([cx - 48, cy - 18, cx + 48, cy + 44], radius=8, fill=accent)
        f_small = _load_font(22, bold=True)
        _draw_centered_wrapped(draw, fallback_title[:48], y1 - 110, canvas.width, f_small, (229, 231, 235), max_chars=26, max_lines=2)


def _format_price(price: str, currency: str) -> str:
    sym = {"USD": "$", "EUR": "€", "GBP": "£", "CAD": "CA$", "AUD": "A$"}.get((currency or "USD").upper(), f"{currency} ")
    return f"{sym}{price}"


def render_product_reel(
    product: dict[str, Any],
    output_path: Path,
    *,
    template_key: str = "luxury",
    hook_text: str = "",
    cta_text: str = "Shop Now",
    store_name: str = "",
) -> dict[str, Any]:
    """Render a crisp 9-second 720x1280 vertical 9:16 H.264 MP4 reel using Pillow + FFmpeg."""
    tpl = TEMPLATES.get(template_key) or TEMPLATES["luxury"]
    w, h = 720, 1280
    accent = tpl["accent"]
    accent_fg = tpl["accent_fg"]

    title = str(product.get("title") or "Featured Product").strip()
    vendor = str(product.get("vendor") or store_name or "Shopify Store").strip()
    price = str(product.get("price") or "29.00").strip()
    compare_at = str(product.get("compare_at_price") or "").strip()
    currency = str(product.get("currency") or "USD").strip()
    hook = (hook_text or "").strip() or tpl["default_hook"]
    cta = (cta_text or "").strip() or "Shop Now"

    photo = _download_product_image(str(product.get("image_url") or ""))
    if photo is None:
        for alt_url in (product.get("images") or []):
            photo = _download_product_image(str(alt_url))
            if photo is not None:
                break

    f_pill = _load_font(22, bold=True)
    f_h1 = _load_font(48, bold=True)
    f_h2 = _load_font(36, bold=True)
    f_body = _load_font(28, bold=False)
    f_price = _load_font(54, bold=True)
    f_cta = _load_font(34, bold=True)

    output_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="reelpulse_") as tmp:
        tdir = Path(tmp)

        # Scene 1 (0–3s): Scroll-stopping Hook + Product Hero Frame
        s1 = _gradient_canvas(w, h, tpl["bg_top"], tpl["bg_bot"])
        d1 = ImageDraw.Draw(s1)
        _draw_pill_centered(d1, tpl["pill"], 96, w, f_pill, accent, accent_fg)
        _draw_centered_wrapped(d1, hook, 174, w, f_h1, (255, 255, 255), max_chars=20, line_gap=14, max_lines=3)
        _paste_product_photo(s1, photo, (76, 390, 644, 1020), accent, title)
        _draw_centered_wrapped(d1, vendor.upper(), 1074, w, f_pill, (209, 213, 219), max_chars=30, max_lines=1)
        p1 = tdir / "scene_1.png"
        s1.save(p1, "PNG")

        # Scene 2 (3–6s): Product Spotlight + Verified Price & Features
        s2 = _gradient_canvas(w, h, tpl["bg_bot"], tpl["bg_top"])
        d2 = ImageDraw.Draw(s2)
        _paste_product_photo(s2, photo, (90, 120, 630, 680), accent, title)
        _draw_centered_wrapped(d2, title, 728, w, f_h2, (255, 255, 255), max_chars=24, line_gap=12, max_lines=2)
        price_str = _format_price(price, currency)
        if compare_at and compare_at != price:
            price_str = f"{price_str}  (Was {_format_price(compare_at, currency)})"
        _draw_centered_wrapped(d2, price_str, 876, w, f_price if len(price_str) < 12 else f_h2, accent, max_chars=24, max_lines=1)
        desc = str(product.get("description") or "").strip()
        highlight = desc[:96] + ("..." if len(desc) > 96 else "") if desc else "In Stock & Ready to Ship"
        _draw_centered_wrapped(d2, highlight, 976, w, f_body, (209, 213, 219), max_chars=32, line_gap=10, max_lines=3)
        p2 = tdir / "scene_2.png"
        s2.save(p2, "PNG")

        # Scene 3 (6–9s): High-Converting Offer & CTA End Card
        s3 = _gradient_canvas(w, h, tpl["bg_top"], tpl["bg_bot"])
        d3 = ImageDraw.Draw(s3)
        _draw_pill_centered(d3, vendor.upper()[:28], 190, w, f_pill, (38, 44, 58), (243, 244, 246))
        _draw_centered_wrapped(d3, title, 286, w, f_h1, (255, 255, 255), max_chars=20, line_gap=14, max_lines=3)
        _draw_centered_wrapped(d3, _format_price(price, currency), 544, w, f_price, accent, max_chars=16, max_lines=1)
        _draw_pill_centered(d3, cta, 690, w, f_cta, accent, accent_fg, px=56, py=24)
        _draw_centered_wrapped(d3, "Tap below to shop directly", 844, w, f_body, (209, 213, 219), max_chars=30, max_lines=1)
        # Subtle geometric motion accents at bottom
        d3.rounded_rectangle([240, 940, 480, 948], radius=4, fill=accent)
        p3 = tdir / "scene_3.png"
        s3.save(p3, "PNG")

        # Encode smooth crossfade 9:16 H.264 MP4 + silent stereo AAC track (low RAM single-thread)
        cmd = [
            "ffmpeg", "-y",
            "-threads", "1",
            "-loop", "1", "-t", "3.4", "-i", str(p1),
            "-loop", "1", "-t", "3.4", "-i", str(p2),
            "-loop", "1", "-t", "3.2", "-i", str(p3),
            "-f", "lavfi", "-t", "9.0", "-i", "anullsrc=r=44100:cl=stereo",
            "-filter_complex",
            (
                "[0:v]format=yuv420p,fps=24[v0];"
                "[1:v]format=yuv420p,fps=24[v1];"
                "[2:v]format=yuv420p,fps=24[v2];"
                "[v0][v1]xfade=transition=fade:duration=0.4:offset=3.0[x01];"
                "[x01][v2]xfade=transition=fade:duration=0.4:offset=6.0[vout]"
            ),
            "-map", "[vout]",
            "-map", "3:a",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            "-c:a", "aac", "-b:a", "64k", "-shortest",
            str(output_path),
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    return {
        "file_path": str(output_path),
        "file_size": output_path.stat().st_size,
        "duration_sec": 9.0,
        "width": w,
        "height": h,
        "template_key": template_key if template_key in TEMPLATES else "luxury",
    }


def build_demo_products() -> list[dict[str, Any]]:
    return [
        {
            "product_gid": "gid://shopify/Product/99001001",
            "handle": "ethiopian-yirgacheffe-whole-bean",
            "title": "Single-Origin Ethiopian Yirgacheffe (340g)",
            "vendor": "Velvet Roasters",
            "product_type": "Specialty Coffee",
            "price": "24.00",
            "compare_at_price": "29.00",
            "currency": "USD",
            "image_url": "",
            "images": [],
            "tags": ["coffee", "single-origin", "bestseller"],
            "description": "Washed light roast with bright bergamot, jasmine blossom, and sweet peach notes.",
            "is_demo": True,
        },
        {
            "product_gid": "gid://shopify/Product/99001002",
            "handle": "artisan-smoked-sea-salt-dark-chocolate",
            "title": "72% Smoked Sea Salt Dark Chocolate Bar",
            "vendor": "Velvet Cacao",
            "product_type": "Craft Chocolate",
            "price": "14.50",
            "compare_at_price": "",
            "currency": "USD",
            "image_url": "",
            "images": [],
            "tags": ["chocolate", "organic", "gift"],
            "description": "Stone-ground single-estate Ecuadorian cacao finished with flaky smoked sea salt.",
            "is_demo": True,
        },
        {
            "product_gid": "gid://shopify/Product/99001003",
            "handle": "ceremonial-uji-matcha-tin",
            "title": "First-Harvest Ceremonial Uji Matcha (50g)",
            "vendor": "Kyo Tea Co",
            "product_type": "Matcha",
            "price": "38.00",
            "compare_at_price": "44.00",
            "currency": "USD",
            "image_url": "",
            "images": [],
            "tags": ["matcha", "ceremonial", "kyoto"],
            "description": "Shade-grown stone-milled Uji matcha with velvety umami finish and vibrant emerald crema.",
            "is_demo": True,
        },
    ]
