# -*- coding: utf-8 -*-
"""
ReelPulse: AI Product Reels — Standalone Production Shopify Embedded App (FastAPI):
  - App Bridge v4 + zero-cookie HS256 Session Token verification (60s leeway)
  - RFC 8693 Expiring Offline Token Exchange (`expiring=1`) + `GET /` pre-exchange + auto 401/403 re-exchange
  - Instant 9:16 vertical product reel MP4 rendering (Pillow + FFmpeg single-threaded low-RAM)
  - 1-click Shopify Product Media push (`stagedUploadsCreate` -> `productCreateMedia`)
  - Shopify Managed Pricing: Free (3 reels/mo) vs Growth ($29/mo unlimited) vs Pro Studio ($79/mo + 4 bespoke AI commercials/mo)
  - Mandatory GDPR compliance webhooks + `app/uninstalled` (purges DB rows & MP4 files on disk)
"""
from __future__ import annotations

import logging
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from . import config
from .db import (
    count_monthly_usage,
    create_reel_record,
    get_product,
    get_reel,
    get_reel_by_token,
    get_shop,
    init_db,
    list_products,
    list_reels,
    list_studio_briefs,
    log_compliance_event,
    mark_reel_published,
    record_usage,
    redact_shop_data,
    save_studio_brief,
    upsert_products,
    upsert_shop,
)
from .security import (
    SessionTokenError,
    sanitize_shop_domain,
    shop_handle_from_domain,
    verify_oauth_hmac,
    verify_session_token,
    verify_webhook_hmac,
)
from .shopify_client import (
    ShopifyAuthError,
    exchange_id_token_for_access_token,
    fetch_shop_and_plan,
    fetch_shopify_products,
    publish_video_to_shopify_product,
)
from .video_engine import TEMPLATES, build_demo_products, render_product_reel

logger = logging.getLogger("uvicorn.error")
BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


class AuthContext(BaseModel):
    shop: str
    id_token: str
    sub: str = ""
    is_local_dev: bool = False


class RenderReelReq(BaseModel):
    product_id: int
    template_key: str = "luxury"
    hook_text: str = ""
    cta_text: str = "Shop Now"


class StudioBriefReq(BaseModel):
    product_title: str
    product_url: str = ""
    style_notes: str = ""
    contact_email: str = ""


def _runtime_api_key() -> str:
    return os.getenv("REELPULSE_SHOPIFY_API_KEY", config.SHOPIFY_API_KEY).strip()


def _runtime_api_secret() -> str:
    return os.getenv("REELPULSE_SHOPIFY_API_SECRET", config.SHOPIFY_API_SECRET).strip()


def _is_local_dev_allowed() -> bool:
    return os.getenv("REELPULSE_LOCAL_DEV", "0") == "1" and not _runtime_api_key()


def _pricing_url_for_shop(shop_domain: str) -> str:
    handle = shop_handle_from_domain(shop_domain)
    app_handle = os.getenv("REELPULSE_APP_HANDLE", config.APP_HANDLE).strip()
    if not handle:
        return "https://admin.shopify.com"
    return f"https://admin.shopify.com/store/{handle}/charges/{app_handle}/pricing_plans"


async def require_shopify_session(
    request: Request,
    authorization: str | None = Header(default=None),
    x_shopify_session_token: str | None = Header(default=None, alias="X-Shopify-Session-Token"),
) -> AuthContext:
    if _is_local_dev_allowed():
        shop = sanitize_shop_domain(request.query_params.get("shop") or "demo-preview.myshopify.com") or "demo-preview.myshopify.com"
        return AuthContext(shop=shop, id_token="local-dev-token", sub="local-dev", is_local_dev=True)

    token = ""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()
    elif x_shopify_session_token:
        token = x_shopify_session_token.strip()

    if not token:
        logger.warning("ReelPulse 401 on %s: missing Bearer token", request.url.path)
        raise HTTPException(
            status_code=401,
            detail="Missing Shopify session token",
            headers={"X-Shopify-Retry-Invalid-Session-Request": "1"},
        )
    try:
        claims = verify_session_token(token, _runtime_api_key(), _runtime_api_secret())
    except SessionTokenError as exc:
        logger.warning("ReelPulse 401 on %s: %s", request.url.path, exc)
        raise HTTPException(
            status_code=401,
            detail=str(exc),
            headers={"X-Shopify-Retry-Invalid-Session-Request": "1"},
        ) from exc

    return AuthContext(shop=claims["_shop"], id_token=token, sub=str(claims.get("sub") or ""))


async def _ensure_offline_token(ctx: AuthContext, force_refresh: bool = False) -> dict[str, Any]:
    row = get_shop(ctx.shop)
    if ctx.is_local_dev:
        return row or upsert_shop(ctx.shop, plan_name="Free", plan_is_paid=False, plan_is_studio=False)
    if not force_refresh and row and row.get("access_token"):
        return row
    try:
        ex = await exchange_id_token_for_access_token(
            ctx.shop,
            ctx.id_token,
            api_key=_runtime_api_key(),
            api_secret=_runtime_api_secret(),
        )
        access_token = str(ex.get("access_token") or "").strip()
        scopes = str(ex.get("scope") or config.SHOPIFY_SCOPES).strip()
        if access_token:
            row = upsert_shop(ctx.shop, access_token=access_token, scopes=scopes)
            return row
    except Exception as exc:
        logger.warning("ReelPulse token exchange failed for %s: %s", ctx.shop, exc)
    return row or upsert_shop(ctx.shop)


async def _refresh_shop_and_plan_live(ctx: AuthContext, shop_row: dict[str, Any]) -> dict[str, Any]:
    if ctx.is_local_dev or not shop_row.get("access_token"):
        return shop_row
    token = str(shop_row.get("access_token") or "")
    for attempt in range(2):
        try:
            info = await fetch_shop_and_plan(ctx.shop, token)
            logger.info(
                "ReelPulse GraphQL ShopAndBilling OK for %s: display=%s plan=%s is_paid=%s is_studio=%s subs=%s",
                ctx.shop,
                info.get("store_display_name"),
                info.get("plan_name"),
                info.get("plan_is_paid"),
                info.get("plan_is_studio"),
                info.get("subscriptions_count"),
            )
            return upsert_shop(
                ctx.shop,
                plan_name=info["plan_name"],
                plan_status=info["plan_status"],
                plan_is_paid=info["plan_is_paid"],
                plan_is_studio=info["plan_is_studio"],
                store_display_name=info["store_display_name"],
                primary_url=info["primary_url"],
                currency_code=info["currency_code"],
            )
        except ShopifyAuthError as exc:
            logger.warning("ReelPulse stored token rejected for %s (attempt %s): %s", ctx.shop, attempt + 1, exc)
            if attempt == 0:
                refreshed = await _ensure_offline_token(ctx, force_refresh=True)
                token = str(refreshed.get("access_token") or "")
                shop_row = refreshed
                if not token:
                    break
            else:
                break
        except Exception as exc:
            logger.warning("ReelPulse live plan refresh failed for %s: %s", ctx.shop, exc)
            break
    return shop_row


def create_reelpulse_app() -> FastAPI:
    init_db()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        init_db()
        yield

    application = FastAPI(
        title="ReelPulse: AI Product Reels — Shopify Embedded App",
        version="1.0.0",
        lifespan=lifespan,
    )

    @application.middleware("http")
    async def shopify_frame_headers(request: Request, call_next):
        response = await call_next(request)
        shop = sanitize_shop_domain(request.query_params.get("shop") or "")
        if shop:
            response.headers["Content-Security-Policy"] = f"frame-ancestors https://{shop} https://admin.shopify.com;"
        else:
            response.headers["Content-Security-Policy"] = "frame-ancestors https://*.myshopify.com https://admin.shopify.com 'self';"
        return response

    @application.get("/health")
    async def health():
        return {
            "status": "ok",
            "app": config.APP_NAME,
            "api_version": config.SHOPIFY_API_VERSION,
            "configured": bool(_runtime_api_key() and _runtime_api_secret()),
        }

    @application.get("/", response_class=HTMLResponse)
    async def embedded_index(request: Request):
        init_db()
        shop = sanitize_shop_domain(request.query_params.get("shop") or "")
        qp_id_token = (request.query_params.get("id_token") or "").strip()
        if qp_id_token and not _is_local_dev_allowed():
            try:
                claims = verify_session_token(qp_id_token, _runtime_api_key(), _runtime_api_secret())
                ctx = AuthContext(shop=claims["_shop"], id_token=qp_id_token, sub=str(claims.get("sub") or ""))
                shop = ctx.shop
                shop_row = await _ensure_offline_token(ctx)
                if shop_row.get("access_token"):
                    await _refresh_shop_and_plan_live(ctx, shop_row)
            except Exception as exc:
                logger.warning("ReelPulse GET / id_token pre-exchange skipped for %s: %s", shop or "unknown", exc)
        root_path = (request.scope.get("root_path") or "").rstrip("/")
        return templates.TemplateResponse(
            request,
            "app.html",
            {
                "shopify_api_key": _runtime_api_key(),
                "shop_domain": shop,
                "app_name": config.APP_NAME,
                "root_path": root_path,
                "free_limit": config.FREE_MONTHLY_REEL_LIMIT,
                "support_email": config.SUPPORT_EMAIL,
                "local_dev": _is_local_dev_allowed(),
            },
        )

    @application.get("/auth/install")
    async def oauth_install(request: Request):
        shop = sanitize_shop_domain(request.query_params.get("shop") or "")
        if not shop:
            raise HTTPException(status_code=400, detail="Valid ?shop=*.myshopify.com parameter required")
        api_key = _runtime_api_key()
        if not api_key:
            raise HTTPException(status_code=503, detail="REELPULSE_SHOPIFY_API_KEY not configured")
        redirect_uri = f"{config.APP_URL}/auth/callback"
        url = (
            f"https://{shop}/admin/oauth/authorize"
            f"?client_id={api_key}&scope={config.SHOPIFY_SCOPES}&redirect_uri={redirect_uri}"
        )
        return RedirectResponse(url=url)

    @application.get("/auth/callback")
    async def oauth_callback(request: Request):
        params = dict(request.query_params)
        shop = sanitize_shop_domain(params.get("shop") or "")
        if not shop or not verify_oauth_hmac(params, _runtime_api_secret()):
            raise HTTPException(status_code=401, detail="Invalid OAuth HMAC or shop domain")
        upsert_shop(shop)
        handle = shop_handle_from_domain(shop)
        app_handle = os.getenv("REELPULSE_APP_HANDLE", config.APP_HANDLE).strip()
        return RedirectResponse(url=f"https://admin.shopify.com/store/{handle}/apps/{app_handle}")

    @application.get("/api/bootstrap")
    async def api_bootstrap(ctx: AuthContext = Depends(require_shopify_session)):
        shop_row = await _ensure_offline_token(ctx)
        if shop_row.get("access_token") and not ctx.is_local_dev:
            shop_row = await _refresh_shop_and_plan_live(ctx, shop_row)

        products = list_products(ctx.shop)
        reels = list_reels(ctx.shop)
        briefs = list_studio_briefs(ctx.shop)
        used = count_monthly_usage(ctx.shop, "reel_render")
        is_paid = bool(shop_row.get("plan_is_paid"))
        is_studio = bool(shop_row.get("plan_is_studio"))

        return {
            "shop": ctx.shop,
            "store_display_name": shop_row.get("store_display_name") or ctx.shop,
            "plan": {
                "name": shop_row.get("plan_name") or "Free",
                "status": shop_row.get("plan_status") or "ACTIVE",
                "is_paid": is_paid,
                "is_studio": is_studio,
                "monthly_used": used,
                "monthly_limit": None if is_paid else config.FREE_MONTHLY_REEL_LIMIT,
                "pricing_url": _pricing_url_for_shop(ctx.shop),
            },
            "templates": [{"key": k, "name": v["name"], "default_hook": v["default_hook"]} for k, v in TEMPLATES.items()],
            "stats": {
                "products_count": len(products),
                "reels_rendered": len(reels),
                "published_to_shopify": sum(1 for r in reels if r.get("published_to_shopify")),
                "studio_briefs": len(briefs),
            },
            "products": products,
            "reels": [
                {
                    "id": r["id"],
                    "product_id": r["product_id"],
                    "product_title": r["product_title"],
                    "template_key": r["template_key"],
                    "hook_text": r["hook_text"],
                    "cta_text": r["cta_text"],
                    "media_token": r["media_token"],
                    "file_size": r["file_size"],
                    "duration_sec": r["duration_sec"],
                    "published_to_shopify": bool(r["published_to_shopify"]),
                    "shopify_media_id": r["shopify_media_id"],
                    "created_at": r["created_at"],
                }
                for r in reels
            ],
            "studio_briefs": briefs,
        }

    @application.post("/api/products/load-demo")
    async def api_load_demo(ctx: AuthContext = Depends(require_shopify_session)):
        upsert_shop(ctx.shop)
        n = upsert_products(ctx.shop, build_demo_products())
        return {"ok": True, "loaded": n, "message": f"Loaded {n} demo products ready for instant 9:16 reel rendering."}

    @application.post("/api/products/sync")
    async def api_sync_products(ctx: AuthContext = Depends(require_shopify_session)):
        shop_row = await _ensure_offline_token(ctx)
        token = str(shop_row.get("access_token") or "")
        if not token:
            n = upsert_products(ctx.shop, build_demo_products())
            return {"ok": True, "synced": n, "source": "demo_fallback", "message": f"Loaded {n} sample products (offline token pending)."}

        items: list[dict[str, Any]] = []
        for attempt in range(2):
            try:
                items = await fetch_shopify_products(ctx.shop, token, first=50)
                break
            except ShopifyAuthError:
                if attempt == 0:
                    refreshed = await _ensure_offline_token(ctx, force_refresh=True)
                    token = str(refreshed.get("access_token") or "")
                    if not token:
                        raise HTTPException(status_code=401, detail="Unable to refresh Shopify token")
                else:
                    raise HTTPException(status_code=401, detail="Shopify Admin API rejected access token")
            except Exception as exc:
                logger.warning("ReelPulse product sync failed for %s: %s", ctx.shop, exc)
                raise HTTPException(status_code=502, detail=f"Shopify sync error: {exc}") from exc

        if not items:
            n = upsert_products(ctx.shop, build_demo_products())
            return {"ok": True, "synced": n, "source": "empty_store_demo", "message": f"Store has 0 live products — loaded {n} sample products for testing."}

        n = upsert_products(ctx.shop, items)
        return {"ok": True, "synced": n, "source": "shopify_live", "message": f"Synced {n} live products from Shopify Admin."}

    @application.post("/api/reels/render")
    async def api_render_reel(req: RenderReelReq, ctx: AuthContext = Depends(require_shopify_session)):
        shop_row = await _ensure_offline_token(ctx)
        if shop_row.get("access_token") and not ctx.is_local_dev:
            shop_row = await _refresh_shop_and_plan_live(ctx, shop_row)

        product = get_product(ctx.shop, req.product_id)
        if not product:
            raise HTTPException(status_code=404, detail="Product not found for this shop")

        is_paid = bool(shop_row.get("plan_is_paid"))
        used = count_monthly_usage(ctx.shop, "reel_render")
        if not is_paid and used >= config.FREE_MONTHLY_REEL_LIMIT:
            raise HTTPException(
                status_code=402,
                detail={
                    "code": "FREE_LIMIT_REACHED",
                    "message": f"Free plan includes {config.FREE_MONTHLY_REEL_LIMIT} instant 9:16 reels/month. Upgrade to Growth ($29/mo) or Pro Studio ($79/mo) via Shopify Managed Pricing for unlimited reels.",
                    "pricing_url": _pricing_url_for_shop(ctx.shop),
                },
            )

        token = secrets.token_urlsafe(12).replace("-", "").replace("_", "")[:16]
        out_path = config.MEDIA_DIR / f"reel_{token}.mp4"
        rendered = render_product_reel(
            product,
            out_path,
            template_key=req.template_key,
            hook_text=req.hook_text,
            cta_text=req.cta_text,
            store_name=str(shop_row.get("store_display_name") or ""),
        )
        reel = create_reel_record(
            shop_domain=ctx.shop,
            product_id=product["id"],
            product_gid=product["product_gid"],
            product_title=product["title"],
            template_key=rendered["template_key"],
            hook_text=req.hook_text or (TEMPLATES.get(rendered["template_key"], {}).get("default_hook", "")),
            cta_text=req.cta_text or "Shop Now",
            media_token=token,
            file_path=rendered["file_path"],
            file_size=rendered["file_size"],
            duration_sec=rendered["duration_sec"],
        )
        record_usage(ctx.shop, "reel_render", str(reel["id"]))
        return {
            "ok": True,
            "reel": reel,
            "message": f"Rendered 9:16 HD Reel ({rendered['file_size'] // 1024} KB) for {product['title']}.",
        }

    @application.post("/api/reels/{reel_id}/publish")
    async def api_publish_reel(reel_id: int, ctx: AuthContext = Depends(require_shopify_session)):
        shop_row = await _ensure_offline_token(ctx)
        reel = get_reel(ctx.shop, reel_id)
        if not reel:
            raise HTTPException(status_code=404, detail="Reel not found for this shop")

        video_path = Path(str(reel.get("file_path") or ""))
        if not video_path.exists():
            raise HTTPException(status_code=404, detail="Rendered MP4 file missing; please re-render")

        token = str(shop_row.get("access_token") or "")
        gid = str(reel.get("product_gid") or "")
        if not token or gid.startswith("gid://shopify/Product/9900"):
            updated = mark_reel_published(ctx.shop, reel_id, "preview-demo-media")
            return {
                "ok": True,
                "mode": "preview",
                "reel": updated,
                "message": "Preview mode: download MP4 directly or sync a live Shopify product to publish via productCreateMedia.",
            }

        res = await publish_video_to_shopify_product(
            ctx.shop,
            token,
            product_gid=gid,
            video_path=video_path,
            alt_text=f"{reel.get('product_title', 'Product')} — 9:16 Reel by ReelPulse",
        )
        updated = mark_reel_published(ctx.shop, reel_id, res["shopify_media_id"])
        return {
            "ok": True,
            "mode": "shopify_live",
            "reel": updated,
            "shopify_media_id": res["shopify_media_id"],
            "message": "Published 9:16 video directly to your Shopify Product Media!",
        }

    @application.get("/api/reels/{reel_id}/download")
    async def api_download_reel(reel_id: int, ctx: AuthContext = Depends(require_shopify_session)):
        reel = get_reel(ctx.shop, reel_id)
        if not reel:
            raise HTTPException(status_code=404, detail="Reel not found for this shop")
        p = Path(str(reel.get("file_path") or ""))
        if not p.exists():
            raise HTTPException(status_code=404, detail="Rendered MP4 file not found")
        return FileResponse(path=str(p), media_type="video/mp4", filename=f"reelpulse_{reel_id}.mp4")

    @application.get("/media/{media_token}.mp4")
    async def public_media_stream(media_token: str):
        reel = get_reel_by_token(media_token)
        if not reel:
            raise HTTPException(status_code=404, detail="Reel not found")
        p = Path(str(reel.get("file_path") or ""))
        if not p.exists():
            raise HTTPException(status_code=404, detail="MP4 file not found")
        return FileResponse(path=str(p), media_type="video/mp4", filename=f"reel_{media_token}.mp4")

    @application.post("/api/studio-brief")
    async def api_submit_studio_brief(req: StudioBriefReq, ctx: AuthContext = Depends(require_shopify_session)):
        shop_row = await _ensure_offline_token(ctx)
        if shop_row.get("access_token") and not ctx.is_local_dev:
            shop_row = await _refresh_shop_and_plan_live(ctx, shop_row)
        if not bool(shop_row.get("plan_is_studio")):
            raise HTTPException(
                status_code=402,
                detail={
                    "code": "STUDIO_PLAN_REQUIRED",
                    "message": "Bespoke cinematic AI commercials (4 custom 1080p ASMR reels/mo) are included in the Pro Studio ($79/mo) plan.",
                    "pricing_url": _pricing_url_for_shop(ctx.shop),
                },
            )
        brief = save_studio_brief(
            ctx.shop,
            req.product_title.strip()[:160],
            req.product_url.strip()[:300],
            req.style_notes.strip()[:1000],
            req.contact_email.strip()[:160],
        )
        return {"ok": True, "brief": brief, "message": "Bespoke Studio brief queued! Delivery within 48 hours."}

    # ==================== MANDATORY GDPR COMPLIANCE & UNINSTALL WEBHOOKS ====================
    async def _handle_signed_webhook(request: Request, forced_topic: str = "") -> JSONResponse:
        raw_body = await request.body()
        hmac_hdr = request.headers.get("X-Shopify-Hmac-Sha256", "")
        if not verify_webhook_hmac(raw_body, hmac_hdr, _runtime_api_secret()):
            raise HTTPException(status_code=401, detail="Invalid webhook HMAC signature")

        topic = (forced_topic or request.headers.get("X-Shopify-Topic") or "").strip().lower()
        shop_domain = sanitize_shop_domain(request.headers.get("X-Shopify-Shop-Domain") or "")
        try:
            body = await request.json() if raw_body else {}
        except Exception:
            body = {}
        if not shop_domain:
            shop_domain = sanitize_shop_domain(str(body.get("shop_domain") or ""))

        if topic in ("customers/data_request", "customers/redact"):
            log_compliance_event(topic, shop_domain or "unknown", "Zero customer PII stored; request acknowledged.")
            return JSONResponse({"ok": True, "topic": topic, "records_found": 0, "redacted": 0})

        if topic in ("shop/redact", "app/uninstalled"):
            stats = redact_shop_data(shop_domain) if shop_domain else {"reels_deleted": 0, "files_deleted": 0, "products_deleted": 0, "shops_deleted": 0}
            log_compliance_event(topic, shop_domain or "unknown", f"Purged tenant catalog, reels & MP4 files: {stats}")
            return JSONResponse({"ok": True, "topic": topic, **stats})

        log_compliance_event(topic or "unknown", shop_domain or "unknown", "Acknowledged signed webhook.")
        return JSONResponse({"ok": True, "topic": topic})

    @application.post("/webhooks/compliance")
    async def webhook_compliance(request: Request):
        return await _handle_signed_webhook(request)

    @application.post("/webhooks/customers/data_request")
    async def webhook_customers_data_request(request: Request):
        return await _handle_signed_webhook(request, forced_topic="customers/data_request")

    @application.post("/webhooks/customers/redact")
    async def webhook_customers_redact(request: Request):
        return await _handle_signed_webhook(request, forced_topic="customers/redact")

    @application.post("/webhooks/shop/redact")
    async def webhook_shop_redact(request: Request):
        return await _handle_signed_webhook(request, forced_topic="shop/redact")

    @application.post("/webhooks/app/uninstalled")
    async def webhook_app_uninstalled(request: Request):
        return await _handle_signed_webhook(request, forced_topic="app/uninstalled")

    # ==================== PUBLIC LEGAL & SUPPORT PAGES ====================
    @application.get("/privacy", response_class=HTMLResponse)
    async def privacy_policy(request: Request):
        return templates.TemplateResponse(
            request,
            "legal.html",
            {"page_kind": "privacy", "app_name": config.APP_NAME, "support_email": config.SUPPORT_EMAIL},
        )

    @application.get("/terms", response_class=HTMLResponse)
    async def terms_page(request: Request):
        return templates.TemplateResponse(
            request,
            "legal.html",
            {"page_kind": "terms", "app_name": config.APP_NAME, "support_email": config.SUPPORT_EMAIL},
        )

    @application.get("/support", response_class=HTMLResponse)
    async def support_page(request: Request):
        return templates.TemplateResponse(
            request,
            "legal.html",
            {"page_kind": "support", "app_name": config.APP_NAME, "support_email": config.SUPPORT_EMAIL},
        )

    @application.get("/screencast.mp4")
    async def screencast_video():
        video_path = BASE_DIR / "static" / "reelpulse_walkthrough.mp4"
        if not video_path.exists():
            raise HTTPException(status_code=404, detail="Screencast video not found")
        return FileResponse(path=str(video_path), media_type="video/mp4", filename="reelpulse_walkthrough.mp4")

    return application


app = create_reelpulse_app()
