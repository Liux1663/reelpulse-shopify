# -*- coding: utf-8 -*-
"""
10-Check Shopify App Store Compliance & Real FFmpeg Rendering Suite for ReelPulse: AI Product Reels:
  1. Health, Privacy, Terms & Support return HTTP 200
  2. Embedded App Bridge v4 script tag + strict CSP frame-ancestors verified
  3. Invalid/missing session tokens rejected with 401 + X-Shopify-Retry-Invalid-Session-Request
  4. Demo catalog + REAL FFmpeg 9:16 MP4 rendering + public /media/{token}.mp4 playback verified
  5. Strict multi-tenant isolation verified (Shop B blocked with 404 on Shop A's products & reels)
  6. Free 3-reel quota wall (402) + Growth unlimited unlock + Pro Studio brief gating verified
  7. Mandatory GDPR webhooks reject bad HMAC (401) & purge DB + rendered MP4 files on disk (200)
  8. RFC 8693 expiring=1 Token Exchange & Growth live billing sync verified
  9. Live Shopify Admin GraphQL product sync + stagedUploadsCreate + productCreateMedia push verified
 10. Auto re-exchange on 403 non-expiring token & Free downgrade state sync verified
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TMP_DIR = Path(tempfile.mkdtemp(prefix="reelpulse_test_"))
os.environ["REELPULSE_DB_PATH"] = str(TMP_DIR / "test_reelpulse.db")
os.environ["REELPULSE_SHOPIFY_API_KEY"] = "test_reelpulse_api_key_999"
os.environ["REELPULSE_SHOPIFY_API_SECRET"] = "test_reelpulse_secret_999"
os.environ["REELPULSE_APP_HANDLE"] = "reelpulse-ai-product-reels"

from fastapi.testclient import TestClient  # noqa: E402
from app import config, db, shopify_client  # noqa: E402
from app.main import create_reelpulse_app  # noqa: E402
from app.security import compute_webhook_hmac, create_test_session_token  # noqa: E402

config.MEDIA_DIR = TMP_DIR / "reels"
config.MEDIA_DIR.mkdir(parents=True, exist_ok=True)

SHOP_A = "velvet-roasters-test.myshopify.com"
SHOP_B = "other-store-test.myshopify.com"
API_KEY = os.environ["REELPULSE_SHOPIFY_API_KEY"]
API_SECRET = os.environ["REELPULSE_SHOPIFY_API_SECRET"]


def auth_headers(shop: str) -> dict[str, str]:
    tok = create_test_session_token(shop, API_KEY, API_SECRET)
    return {"Authorization": f"Bearer {tok}"}


def run_all_checks() -> None:
    app = create_reelpulse_app()
    client = TestClient(app)

    # 1. Health & legal pages
    for path in ("/health", "/privacy", "/terms", "/support"):
        r = client.get(path)
        assert r.status_code == 200, f"{path} failed: {r.status_code}"
    assert client.get("/health").json()["configured"] is True
    print("[PASS] 1. Health, Privacy, Terms & Support return HTTP 200")

    # 2. Embedded App Bridge v4 + CSP frame-ancestors
    r_idx = client.get(f"/?shop={SHOP_A}")
    assert r_idx.status_code == 200
    assert "cdn.shopify.com/shopifycloud/app-bridge.js" in r_idx.text
    assert f"frame-ancestors https://{SHOP_A} https://admin.shopify.com;" in r_idx.headers.get("content-security-policy", "")
    print("[PASS] 2. Embedded App Bridge v4 script tag + strict CSP frame-ancestors verified")

    # 3. Invalid/missing session tokens rejected with 401
    r_noauth = client.get("/api/bootstrap")
    assert r_noauth.status_code == 401
    assert r_noauth.headers.get("x-shopify-retry-invalid-session-request") == "1"
    bad_tok = create_test_session_token(SHOP_A, API_KEY, "wrong_secret")
    r_bad = client.get("/api/bootstrap", headers={"Authorization": f"Bearer {bad_tok}"})
    assert r_bad.status_code == 401
    print("[PASS] 3. Invalid/missing session tokens rejected with 401 + Retry header")

    # Mock token exchange off for offline unit steps 4-7
    with patch("app.main.exchange_id_token_for_access_token", new=AsyncMock(side_effect=RuntimeError("offline unit test"))):
        # 4. Demo catalog + REAL FFmpeg 9:16 MP4 render + public playback
        r_demo = client.post("/api/products/load-demo", headers=auth_headers(SHOP_A))
        assert r_demo.status_code == 200 and r_demo.json()["loaded"] == 3
        boot = client.get("/api/bootstrap", headers=auth_headers(SHOP_A)).json()
        pid = boot["products"][0]["id"]

        r_ren = client.post(
            "/api/reels/render",
            json={"product_id": pid, "template_key": "luxury", "hook_text": "Stop scrolling for this roast.", "cta_text": "Shop Now"},
            headers=auth_headers(SHOP_A),
        )
        assert r_ren.status_code == 200, r_ren.text
        reel = r_ren.json()["reel"]
        assert Path(reel["file_path"]).exists() and reel["file_size"] > 20_000
        r_stream = client.get(f"/media/{reel['media_token']}.mp4")
        assert r_stream.status_code == 200 and r_stream.headers.get("content-type") == "video/mp4"
        assert len(r_stream.content) == reel["file_size"]
        print(f"[PASS] 4. Demo catalog + REAL FFmpeg 9:16 MP4 render ({reel['file_size'] // 1024} KB) & streaming verified")

        # 5. Multi-tenant isolation (Shop B cannot access Shop A's product or reel)
        r_b1 = client.post("/api/reels/render", json={"product_id": pid, "template_key": "promo"}, headers=auth_headers(SHOP_B))
        assert r_b1.status_code == 404
        r_b2 = client.get(f"/api/reels/{reel['id']}/download", headers=auth_headers(SHOP_B))
        assert r_b2.status_code == 404
        print("[PASS] 5. Strict multi-tenant isolation verified (Shop B blocked with 404)")

        # 6. Free 3-reel quota wall (402) + Growth unlock + Pro Studio brief gating
        for tpl in ("viral_hook", "promo"):
            rr = client.post("/api/reels/render", json={"product_id": pid, "template_key": tpl}, headers=auth_headers(SHOP_A))
            assert rr.status_code == 200
        r_wall = client.post("/api/reels/render", json={"product_id": pid, "template_key": "luxury"}, headers=auth_headers(SHOP_A))
        assert r_wall.status_code == 402
        assert "pricing_plans" in r_wall.json()["detail"]["pricing_url"]

        # Pro Studio brief rejected on Free & Growth, allowed on Pro Studio
        r_br_free = client.post("/api/studio-brief", json={"product_title": "Hero Bean"}, headers=auth_headers(SHOP_A))
        assert r_br_free.status_code == 402

        db.upsert_shop(SHOP_A, plan_name="Growth", plan_is_paid=True, plan_is_studio=False)
        r_unlim = client.post("/api/reels/render", json={"product_id": pid, "template_key": "luxury"}, headers=auth_headers(SHOP_A))
        assert r_unlim.status_code == 200
        assert client.post("/api/studio-brief", json={"product_title": "Hero Bean"}, headers=auth_headers(SHOP_A)).status_code == 402

        db.upsert_shop(SHOP_A, plan_name="Pro Studio", plan_is_paid=True, plan_is_studio=True)
        r_br_ok = client.post(
            "/api/studio-brief",
            json={"product_title": "Hero Bean", "contact_email": "owner@velvet.com", "style_notes": "ASMR pour"},
            headers=auth_headers(SHOP_A),
        )
        assert r_br_ok.status_code == 200
        print("[PASS] 6. Free 3-reel quota wall (402), Growth unlimited & Pro Studio brief gating verified")

        # 7. GDPR webhooks reject bad HMAC & purge DB + rendered MP4 files on disk
        payload_bytes = json.dumps({"shop_domain": SHOP_A}).encode("utf-8")
        assert client.post("/webhooks/shop/redact", content=payload_bytes, headers={"X-Shopify-Hmac-Sha256": "invalid"}).status_code == 401
        valid_sig = compute_webhook_hmac(payload_bytes, API_SECRET)
        r_red = client.post(
            "/webhooks/shop/redact",
            content=payload_bytes,
            headers={"X-Shopify-Hmac-Sha256": valid_sig, "X-Shopify-Topic": "shop/redact", "X-Shopify-Shop-Domain": SHOP_A},
        )
        assert r_red.status_code == 200
        body_red = r_red.json()
        assert body_red["reels_deleted"] == 4 and body_red["files_deleted"] == 4
        assert not Path(reel["file_path"]).exists()
        print("[PASS] 7. Mandatory GDPR webhooks reject bad HMAC (401) & purge DB + MP4 files on disk (200)")

    # 8. RFC 8693 expiring=1 token exchange & Growth live sync
    captured_form: dict = {}

    class FakeResp:
        def __init__(self, status_code: int, data: dict):
            self.status_code = status_code
            self._data = data
            self.text = json.dumps(data)

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

        def json(self) -> dict:
            return self._data

    async def fake_post(self, url, data=None, json=None, headers=None, files=None):
        if "/admin/oauth/access_token" in url:
            captured_form.update(data or {})
            return FakeResp(200, {"access_token": "shpat_expiring_live_tok", "scope": "read_products,write_products,write_files", "expires_in": 3599})
        if "/graphql.json" in url:
            q = (json or {}).get("query", "")
            if "ReelPulseShopAndBilling" in q:
                return FakeResp(
                    200,
                    {
                        "data": {
                            "shop": {"name": "Velvet Roasters", "currencyCode": "USD", "primaryDomain": {"url": "https://velvetroasters.com"}},
                            "currentAppInstallation": {"activeSubscriptions": [{"id": "gid://shopify/AppSubscription/1", "name": "Growth", "status": "ACTIVE", "test": True}]},
                        }
                    },
                )
            if "ReelPulseProducts" in q:
                return FakeResp(
                    200,
                    {
                        "data": {
                            "products": {
                                "edges": [
                                    {
                                        "node": {
                                            "id": "gid://shopify/Product/88001",
                                            "handle": "espresso-blend",
                                            "title": "Velvet Crema Espresso",
                                            "vendor": "Velvet Roasters",
                                            "productType": "Coffee",
                                            "description": "Rich chocolate crema espresso roast.",
                                            "tags": ["espresso"],
                                            "featuredImage": None,
                                            "images": {"edges": []},
                                            "priceRangeV2": {"minVariantPrice": {"amount": "22.00", "currencyCode": "USD"}},
                                            "compareAtPriceRange": {"maxVariantCompareAtPrice": {"amount": "26.00"}},
                                        }
                                    }
                                ]
                            }
                        }
                    },
                )
            if "ReelPulseStagedUpload" in q:
                return FakeResp(
                    200,
                    {
                        "data": {
                            "stagedUploadsCreate": {
                                "stagedTargets": [
                                    {
                                        "url": "https://shopify-staged-uploads.storage.googleapis.com/upload",
                                        "resourceUrl": "https://shopify-staged-uploads.storage.googleapis.com/tmp/reel.mp4",
                                        "parameters": [{"name": "key", "value": "tmp/reel.mp4"}],
                                    }
                                ],
                                "userErrors": [],
                            }
                        }
                    },
                )
            if "ReelPulseAttachMedia" in q:
                return FakeResp(
                    200,
                    {
                        "data": {
                            "productCreateMedia": {
                                "media": [{"id": "gid://shopify/Video/777001", "status": "UPLOADED", "mediaContentType": "VIDEO"}],
                                "mediaUserErrors": [],
                            }
                        }
                    },
                )
        if "shopify-staged-uploads" in url:
            return FakeResp(201, {"ok": True})
        return FakeResp(404, {})

    with patch("httpx.AsyncClient.post", new=fake_post):
        boot_live = client.get("/api/bootstrap", headers=auth_headers(SHOP_A))
        assert boot_live.status_code == 200
        assert captured_form.get("expiring") == "1"
        assert captured_form.get("subject_token_type") == "urn:ietf:params:oauth:token-type:id_token"
        assert boot_live.json()["plan"]["name"] == "Growth"
        assert boot_live.json()["plan"]["is_paid"] is True
        print("[PASS] 8. RFC 8693 expiring=1 Token Exchange & Growth live billing sync verified")

        # 9. Live product sync + render + stagedUploadsCreate + productCreateMedia push
        r_sync = client.post("/api/products/sync", headers=auth_headers(SHOP_A))
        assert r_sync.status_code == 200 and r_sync.json()["source"] == "shopify_live"
        live_pid = client.get("/api/bootstrap", headers=auth_headers(SHOP_A)).json()["products"][0]["id"]
        r_ren2 = client.post("/api/reels/render", json={"product_id": live_pid, "template_key": "viral_hook"}, headers=auth_headers(SHOP_A))
        assert r_ren2.status_code == 200
        live_reel_id = r_ren2.json()["reel"]["id"]
        r_pub = client.post(f"/api/reels/{live_reel_id}/publish", headers=auth_headers(SHOP_A))
        assert r_pub.status_code == 200 and r_pub.json()["mode"] == "shopify_live"
        assert r_pub.json()["shopify_media_id"] == "gid://shopify/Video/777001"
        print("[PASS] 9. Live Shopify Admin GraphQL product sync & video publish (productCreateMedia) verified")

    # 10. Auto re-exchange on 403 non-expiring token & Free downgrade state sync
    call_count = {"graphql": 0, "exchange": 0}

    async def fake_post_403(self, url, data=None, json=None, headers=None, files=None):
        if "/admin/oauth/access_token" in url:
            call_count["exchange"] += 1
            return FakeResp(200, {"access_token": "shpat_fresh_expiring_v2", "scope": "read_products,write_products,write_files", "expires_in": 3599})
        if "/graphql.json" in url:
            call_count["graphql"] += 1
            if headers and headers.get("X-Shopify-Access-Token") == "shpat_old_nonexpiring":
                return FakeResp(403, {"errors": "[API] Non-expiring access tokens are no longer accepted for the Admin API."})
            return FakeResp(
                200,
                {
                    "data": {
                        "shop": {"name": "Velvet Roasters", "currencyCode": "USD", "primaryDomain": {"url": "https://velvetroasters.com"}},
                        "currentAppInstallation": {"activeSubscriptions": []},
                    }
                },
            )
        return FakeResp(404, {})

    db.upsert_shop(SHOP_A, access_token="shpat_old_nonexpiring", plan_name="Growth", plan_is_paid=True)
    with patch("httpx.AsyncClient.post", new=fake_post_403):
        r_down = client.get("/api/bootstrap", headers=auth_headers(SHOP_A))
        assert r_down.status_code == 200
        assert call_count["exchange"] == 1
        assert r_down.json()["plan"]["name"] == "Free"
        assert r_down.json()["plan"]["is_paid"] is False
    print("[PASS] 10. Auto re-exchange on 403 non-expiring token & Free downgrade state sync verified")

    print("\nALL 10/10 REELPULSE SHOPIFY APP STORE COMPLIANCE & FFMPEG RENDER CHECKS PASSED!")


if __name__ == "__main__":
    run_all_checks()
