# -*- coding: utf-8 -*-
"""Environment-driven configuration for ReelPulse: AI Product Reels Shopify App."""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
MEDIA_DIR = DATA_DIR / "reels"
DATA_DIR.mkdir(parents=True, exist_ok=True)
MEDIA_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = Path(os.getenv("REELPULSE_DB_PATH") or str(DATA_DIR / "reelpulse_shopify.db"))

SHOPIFY_API_KEY = os.getenv("REELPULSE_SHOPIFY_API_KEY", "").strip()
SHOPIFY_API_SECRET = os.getenv("REELPULSE_SHOPIFY_API_SECRET", "").strip()
SHOPIFY_API_VERSION = os.getenv("REELPULSE_SHOPIFY_API_VERSION", "2026-01").strip()
SHOPIFY_SCOPES = os.getenv(
    "REELPULSE_SHOPIFY_SCOPES",
    "read_products,write_products,write_files",
).strip()

APP_NAME = os.getenv("REELPULSE_APP_NAME", "ReelPulse: AI Product Reels").strip()
APP_HANDLE = os.getenv("REELPULSE_APP_HANDLE", "reelpulse-ai-product-reels").strip()
APP_URL = os.getenv("REELPULSE_APP_URL", "https://reelpulse-shopify.onrender.com").rstrip("/")
SUPPORT_EMAIL = os.getenv("REELPULSE_SUPPORT_EMAIL", "liux1663a@gmail.com").strip()

# Shopify Managed Pricing limits
FREE_MONTHLY_REEL_LIMIT = int(os.getenv("REELPULSE_FREE_MONTHLY_LIMIT", "3"))
PAID_PLAN_NAMES = ("Growth", "Pro", "Pro Studio", "Pro Unlimited", "Scale")
STUDIO_PLAN_NAMES = ("Pro Studio", "Studio", "Scale")
