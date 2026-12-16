# -*- coding: utf-8 -*-
"""
Multi-tenant SQLite persistence for ReelPulse: AI Product Reels:
  - Strict per-shop tenant isolation on every query
  - Zero customer PII stored (product catalog + rendered video reel records + optional Pro Studio briefs)
  - Full tenant purge on app/uninstalled and shop/redact (including rendered MP4 files on disk!)
"""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from . import config


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    db_path = config.DB_PATH
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    with get_conn() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS shops (
                shop_domain TEXT PRIMARY KEY,
                access_token TEXT NOT NULL DEFAULT '',
                scopes TEXT NOT NULL DEFAULT '',
                plan_name TEXT NOT NULL DEFAULT 'Free',
                plan_status TEXT NOT NULL DEFAULT 'ACTIVE',
                plan_is_paid INTEGER NOT NULL DEFAULT 0,
                plan_is_studio INTEGER NOT NULL DEFAULT 0,
                store_display_name TEXT NOT NULL DEFAULT '',
                primary_url TEXT NOT NULL DEFAULT '',
                currency_code TEXT NOT NULL DEFAULT 'USD',
                installed_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                shop_domain TEXT NOT NULL,
                product_gid TEXT NOT NULL,
                handle TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                vendor TEXT NOT NULL DEFAULT '',
                product_type TEXT NOT NULL DEFAULT '',
                price TEXT NOT NULL DEFAULT '0.00',
                compare_at_price TEXT NOT NULL DEFAULT '',
                currency TEXT NOT NULL DEFAULT 'USD',
                image_url TEXT NOT NULL DEFAULT '',
                images_json TEXT NOT NULL DEFAULT '[]',
                tags_json TEXT NOT NULL DEFAULT '[]',
                description TEXT NOT NULL DEFAULT '',
                is_demo INTEGER NOT NULL DEFAULT 0,
                updated_at REAL NOT NULL,
                UNIQUE(shop_domain, product_gid)
            );

            CREATE TABLE IF NOT EXISTS reels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                shop_domain TEXT NOT NULL,
                product_id INTEGER NOT NULL,
                product_gid TEXT NOT NULL,
                product_title TEXT NOT NULL DEFAULT '',
                template_key TEXT NOT NULL DEFAULT 'luxury',
                hook_text TEXT NOT NULL DEFAULT '',
                cta_text TEXT NOT NULL DEFAULT 'Shop Now',
                media_token TEXT NOT NULL UNIQUE,
                file_path TEXT NOT NULL DEFAULT '',
                file_size INTEGER NOT NULL DEFAULT 0,
                duration_sec REAL NOT NULL DEFAULT 9.0,
                shopify_media_id TEXT NOT NULL DEFAULT '',
                published_to_shopify INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS studio_briefs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                shop_domain TEXT NOT NULL,
                product_title TEXT NOT NULL,
                product_url TEXT NOT NULL DEFAULT '',
                style_notes TEXT NOT NULL DEFAULT '',
                contact_email TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'queued',
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS usage_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                shop_domain TEXT NOT NULL,
                event_type TEXT NOT NULL,
                year_month TEXT NOT NULL,
                ref_id TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS compliance_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic TEXT NOT NULL,
                shop_domain TEXT NOT NULL,
                detail TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL
            );
            """
        )


def current_year_month() -> str:
    return time.strftime("%Y-%m", time.gmtime())


def upsert_shop(
    shop_domain: str,
    *,
    access_token: str | None = None,
    scopes: str | None = None,
    plan_name: str | None = None,
    plan_status: str | None = None,
    plan_is_paid: bool | None = None,
    plan_is_studio: bool | None = None,
    store_display_name: str | None = None,
    primary_url: str | None = None,
    currency_code: str | None = None,
) -> dict[str, Any]:
    now = time.time()
    with get_conn() as c:
        existing = c.execute("SELECT * FROM shops WHERE shop_domain = ?", (shop_domain,)).fetchone()
        if not existing:
            c.execute(
                """
                INSERT INTO shops (
                    shop_domain, access_token, scopes, plan_name, plan_status,
                    plan_is_paid, plan_is_studio, store_display_name, primary_url, currency_code,
                    installed_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    shop_domain,
                    access_token or "",
                    scopes or "",
                    plan_name or "Free",
                    plan_status or "ACTIVE",
                    1 if plan_is_paid else 0,
                    1 if plan_is_studio else 0,
                    store_display_name or shop_domain.split(".")[0].replace("-", " ").title(),
                    primary_url or f"https://{shop_domain}",
                    currency_code or "USD",
                    now,
                    now,
                ),
            )
        else:
            c.execute(
                """
                UPDATE shops SET
                    access_token = COALESCE(?, access_token),
                    scopes = COALESCE(?, scopes),
                    plan_name = COALESCE(?, plan_name),
                    plan_status = COALESCE(?, plan_status),
                    plan_is_paid = COALESCE(?, plan_is_paid),
                    plan_is_studio = COALESCE(?, plan_is_studio),
                    store_display_name = COALESCE(?, store_display_name),
                    primary_url = COALESCE(?, primary_url),
                    currency_code = COALESCE(?, currency_code),
                    updated_at = ?
                WHERE shop_domain = ?
                """,
                (
                    access_token,
                    scopes,
                    plan_name,
                    plan_status,
                    (1 if plan_is_paid else 0) if plan_is_paid is not None else None,
                    (1 if plan_is_studio else 0) if plan_is_studio is not None else None,
                    store_display_name,
                    primary_url,
                    currency_code,
                    now,
                    shop_domain,
                ),
            )
        row = c.execute("SELECT * FROM shops WHERE shop_domain = ?", (shop_domain,)).fetchone()
        return dict(row) if row else {}


def get_shop(shop_domain: str) -> dict[str, Any] | None:
    with get_conn() as c:
        row = c.execute("SELECT * FROM shops WHERE shop_domain = ?", (shop_domain,)).fetchone()
        return dict(row) if row else None


def upsert_products(shop_domain: str, items: list[dict[str, Any]]) -> int:
    now = time.time()
    count = 0
    with get_conn() as c:
        for item in items:
            gid = str(item.get("product_gid") or "").strip()
            if not gid:
                continue
            c.execute(
                """
                INSERT INTO products (
                    shop_domain, product_gid, handle, title, vendor, product_type,
                    price, compare_at_price, currency, image_url, images_json,
                    tags_json, description, is_demo, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(shop_domain, product_gid) DO UPDATE SET
                    handle = excluded.handle,
                    title = excluded.title,
                    vendor = excluded.vendor,
                    product_type = excluded.product_type,
                    price = excluded.price,
                    compare_at_price = excluded.compare_at_price,
                    currency = excluded.currency,
                    image_url = excluded.image_url,
                    images_json = excluded.images_json,
                    tags_json = excluded.tags_json,
                    description = excluded.description,
                    is_demo = excluded.is_demo,
                    updated_at = excluded.updated_at
                """,
                (
                    shop_domain,
                    gid,
                    str(item.get("handle") or ""),
                    str(item.get("title") or "Untitled Product"),
                    str(item.get("vendor") or ""),
                    str(item.get("product_type") or ""),
                    str(item.get("price") or "0.00"),
                    str(item.get("compare_at_price") or ""),
                    str(item.get("currency") or "USD"),
                    str(item.get("image_url") or ""),
                    json.dumps(item.get("images") or [], ensure_ascii=False),
                    json.dumps(item.get("tags") or [], ensure_ascii=False),
                    str(item.get("description") or ""),
                    1 if item.get("is_demo") else 0,
                    now,
                ),
            )
            count += 1
    return count


def list_products(shop_domain: str) -> list[dict[str, Any]]:
    with get_conn() as c:
        rows = c.execute(
            "SELECT * FROM products WHERE shop_domain = ? ORDER BY updated_at DESC, id ASC",
            (shop_domain,),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        try:
            d["images"] = json.loads(d.get("images_json") or "[]")
        except Exception:
            d["images"] = []
        try:
            d["tags"] = json.loads(d.get("tags_json") or "[]")
        except Exception:
            d["tags"] = []
        out.append(d)
    return out


def get_product(shop_domain: str, product_id: int) -> dict[str, Any] | None:
    with get_conn() as c:
        row = c.execute(
            "SELECT * FROM products WHERE shop_domain = ? AND id = ?",
            (shop_domain, product_id),
        ).fetchone()
    if not row:
        return None
    d = dict(row)
    try:
        d["images"] = json.loads(d.get("images_json") or "[]")
    except Exception:
        d["images"] = []
    try:
        d["tags"] = json.loads(d.get("tags_json") or "[]")
    except Exception:
        d["tags"] = []
    return d


def create_reel_record(
    *,
    shop_domain: str,
    product_id: int,
    product_gid: str,
    product_title: str,
    template_key: str,
    hook_text: str,
    cta_text: str,
    media_token: str,
    file_path: str,
    file_size: int,
    duration_sec: float,
) -> dict[str, Any]:
    now = time.time()
    with get_conn() as c:
        cur = c.execute(
            """
            INSERT INTO reels (
                shop_domain, product_id, product_gid, product_title, template_key,
                hook_text, cta_text, media_token, file_path, file_size,
                duration_sec, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                shop_domain,
                product_id,
                product_gid,
                product_title,
                template_key,
                hook_text,
                cta_text,
                media_token,
                file_path,
                file_size,
                duration_sec,
                now,
            ),
        )
        row = c.execute("SELECT * FROM reels WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row) if row else {}


def list_reels(shop_domain: str) -> list[dict[str, Any]]:
    with get_conn() as c:
        rows = c.execute(
            "SELECT * FROM reels WHERE shop_domain = ? ORDER BY created_at DESC LIMIT 50",
            (shop_domain,),
        ).fetchall()
    return [dict(r) for r in rows]


def get_reel(shop_domain: str, reel_id: int) -> dict[str, Any] | None:
    with get_conn() as c:
        row = c.execute(
            "SELECT * FROM reels WHERE shop_domain = ? AND id = ?",
            (shop_domain, reel_id),
        ).fetchone()
    return dict(row) if row else None


def get_reel_by_token(media_token: str) -> dict[str, Any] | None:
    with get_conn() as c:
        row = c.execute("SELECT * FROM reels WHERE media_token = ?", (media_token,)).fetchone()
    return dict(row) if row else None


def mark_reel_published(shop_domain: str, reel_id: int, shopify_media_id: str) -> dict[str, Any] | None:
    with get_conn() as c:
        c.execute(
            """
            UPDATE reels SET published_to_shopify = 1, shopify_media_id = ?
            WHERE shop_domain = ? AND id = ?
            """,
            (shopify_media_id, shop_domain, reel_id),
        )
        row = c.execute(
            "SELECT * FROM reels WHERE shop_domain = ? AND id = ?",
            (shop_domain, reel_id),
        ).fetchone()
    return dict(row) if row else None


def save_studio_brief(
    shop_domain: str,
    product_title: str,
    product_url: str,
    style_notes: str,
    contact_email: str,
) -> dict[str, Any]:
    now = time.time()
    with get_conn() as c:
        cur = c.execute(
            """
            INSERT INTO studio_briefs (shop_domain, product_title, product_url, style_notes, contact_email, status, created_at)
            VALUES (?, ?, ?, ?, ?, 'queued', ?)
            """,
            (shop_domain, product_title, product_url, style_notes, contact_email, now),
        )
        row = c.execute("SELECT * FROM studio_briefs WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row) if row else {}


def list_studio_briefs(shop_domain: str) -> list[dict[str, Any]]:
    with get_conn() as c:
        rows = c.execute(
            "SELECT * FROM studio_briefs WHERE shop_domain = ? ORDER BY created_at DESC LIMIT 20",
            (shop_domain,),
        ).fetchall()
    return [dict(r) for r in rows]


def record_usage(shop_domain: str, event_type: str, ref_id: str = "") -> None:
    with get_conn() as c:
        c.execute(
            "INSERT INTO usage_events (shop_domain, event_type, year_month, ref_id, created_at) VALUES (?, ?, ?, ?, ?)",
            (shop_domain, event_type, current_year_month(), ref_id, time.time()),
        )


def count_monthly_usage(shop_domain: str, event_type: str = "reel_render") -> int:
    with get_conn() as c:
        row = c.execute(
            "SELECT COUNT(*) AS cnt FROM usage_events WHERE shop_domain = ? AND event_type = ? AND year_month = ?",
            (shop_domain, event_type, current_year_month()),
        ).fetchone()
    return int(row["cnt"]) if row else 0


def log_compliance_event(topic: str, shop_domain: str, detail: str) -> None:
    with get_conn() as c:
        c.execute(
            "INSERT INTO compliance_log (topic, shop_domain, detail, created_at) VALUES (?, ?, ?, ?)",
            (topic, shop_domain, detail, time.time()),
        )


def redact_shop_data(shop_domain: str) -> dict[str, int]:
    """Full tenant cleanup on app/uninstalled or shop/redact, including rendered MP4 files on disk."""
    files_deleted = 0
    with get_conn() as c:
        reel_rows = c.execute("SELECT file_path FROM reels WHERE shop_domain = ?", (shop_domain,)).fetchall()
        for r in reel_rows:
            fp = str(r["file_path"] or "")
            if fp:
                try:
                    p = Path(fp)
                    if p.exists():
                        p.unlink()
                        files_deleted += 1
                except Exception:
                    pass
        r_del = c.execute("DELETE FROM reels WHERE shop_domain = ?", (shop_domain,)).rowcount
        p_del = c.execute("DELETE FROM products WHERE shop_domain = ?", (shop_domain,)).rowcount
        b_del = c.execute("DELETE FROM studio_briefs WHERE shop_domain = ?", (shop_domain,)).rowcount
        u_del = c.execute("DELETE FROM usage_events WHERE shop_domain = ?", (shop_domain,)).rowcount
        s_del = c.execute("DELETE FROM shops WHERE shop_domain = ?", (shop_domain,)).rowcount
    return {
        "reels_deleted": r_del,
        "files_deleted": files_deleted,
        "products_deleted": p_del,
        "briefs_deleted": b_del,
        "usage_deleted": u_del,
        "shops_deleted": s_del,
    }
