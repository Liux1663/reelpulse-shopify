# -*- coding: utf-8 -*-
"""
Shopify Admin GraphQL + RFC 8693 Expiring Offline Token Exchange Client for ReelPulse:
  - 2026 mandatory `expiring=1` offline token exchange (`id_token` + `application/x-www-form-urlencoded`)
  - Live Managed Pricing billing detection (`Free`, `Growth`, `Pro Studio`)
  - Live product catalog sync (`products(first: 50)` + `featuredImage` + `images`)
  - 1-click Shopify Video Upload (`stagedUploadsCreate` -> binary multipart POST -> `productCreateMedia`)
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import httpx

from . import config

logger = logging.getLogger("uvicorn.error")


class ShopifyAuthError(RuntimeError):
    """Raised when Shopify rejects an access token (HTTP 401/403 non-expiring token)."""


async def exchange_id_token_for_access_token(
    shop_domain: str,
    session_token: str,
    api_key: str | None = None,
    api_secret: str | None = None,
) -> dict[str, Any]:
    client_id = (api_key or config.SHOPIFY_API_KEY).strip()
    client_secret = (api_secret or config.SHOPIFY_API_SECRET).strip()
    if not client_id or not client_secret:
        raise RuntimeError("REELPULSE_SHOPIFY_API_KEY / REELPULSE_SHOPIFY_API_SECRET not configured")

    url = f"https://{shop_domain}/admin/oauth/access_token"
    payload = {
        "client_id": client_id,
        "client_secret": client_secret,
        "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
        "subject_token": session_token,
        "subject_token_type": "urn:ietf:params:oauth:token-type:id_token",
        "requested_token_type": "urn:shopify:params:oauth:token-type:offline-access-token",
        "expiring": "1",
    }
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(
            url,
            data=payload,
            headers={"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"},
        )
        if resp.status_code >= 400:
            logger.warning("ReelPulse token exchange failed for %s: HTTP %s body=%s", shop_domain, resp.status_code, resp.text[:300])
        resp.raise_for_status()
        data = resp.json()
        logger.info(
            "ReelPulse expiring token exchange succeeded for %s (scope=%s, expires_in=%s)",
            shop_domain,
            data.get("scope", ""),
            data.get("expires_in", ""),
        )
        return data


async def shopify_graphql(
    shop_domain: str,
    access_token: str,
    query: str,
    variables: dict[str, Any] | None = None,
) -> dict[str, Any]:
    url = f"https://{shop_domain}/admin/api/{config.SHOPIFY_API_VERSION}/graphql.json"
    headers = {
        "X-Shopify-Access-Token": access_token,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(url, json={"query": query, "variables": variables or {}}, headers=headers)
        if resp.status_code == 401:
            raise ShopifyAuthError(f"Shopify GraphQL HTTP 401: {resp.text[:250]}")
        if resp.status_code == 403 and (
            "non-expiring" in resp.text.lower()
            or "access token" in resp.text.lower()
            or "invalid api key" in resp.text.lower()
        ):
            raise ShopifyAuthError(f"Shopify GraphQL HTTP 403 token upgrade required: {resp.text[:250]}")
        resp.raise_for_status()
        data = resp.json()
        if data.get("errors"):
            raise RuntimeError(f"Shopify GraphQL error: {data['errors']}")
        return data.get("data") or {}


SHOP_AND_BILLING_QUERY = """
query ReelPulseShopAndBilling {
  shop {
    name
    currencyCode
    primaryDomain {
      url
    }
  }
  currentAppInstallation {
    activeSubscriptions {
      id
      name
      status
      test
    }
  }
}
"""

PRODUCTS_QUERY = """
query ReelPulseProducts($first: Int!) {
  products(first: $first, sortKey: UPDATED_AT, reverse: true) {
    edges {
      node {
        id
        handle
        title
        vendor
        productType
        description
        tags
        featuredImage {
          url
        }
        images(first: 4) {
          edges {
            node {
              url
            }
          }
        }
        priceRangeV2 {
          minVariantPrice {
            amount
            currencyCode
          }
        }
        compareAtPriceRange {
          maxVariantCompareAtPrice {
            amount
          }
        }
      }
    }
  }
}
"""

STAGED_UPLOADS_CREATE = """
mutation ReelPulseStagedUpload($input: [StagedUploadInput!]!) {
  stagedUploadsCreate(input: $input) {
    stagedTargets {
      url
      resourceUrl
      parameters {
        name
        value
      }
    }
    userErrors {
      field
      message
    }
  }
}
"""

PRODUCT_CREATE_MEDIA = """
mutation ReelPulseAttachMedia($productId: ID!, $media: [CreateMediaInput!]!) {
  productCreateMedia(productId: $productId, media: $media) {
    media {
      id
      status
      mediaContentType
    }
    mediaUserErrors {
      field
      message
    }
  }
}
"""


async def fetch_shop_and_plan(shop_domain: str, access_token: str) -> dict[str, Any]:
    data = await shopify_graphql(shop_domain, access_token, SHOP_AND_BILLING_QUERY)
    shop = data.get("shop") or {}
    subs = ((data.get("currentAppInstallation") or {}).get("activeSubscriptions")) or []
    active_sub = next((s for s in subs if str(s.get("status", "")).upper() in ("ACTIVE", "ACCEPTED")), None)
    plan_name = str(active_sub.get("name") or "Free") if active_sub else "Free"
    plan_status = str(active_sub.get("status") or "ACTIVE") if active_sub else "ACTIVE"
    low = plan_name.lower()
    is_paid = bool(active_sub) and (any(p.lower() in low for p in config.PAID_PLAN_NAMES) or low != "free")
    is_studio = bool(active_sub) and any(p.lower() in low for p in config.STUDIO_PLAN_NAMES)
    return {
        "store_display_name": str(shop.get("name") or ""),
        "currency_code": str(shop.get("currencyCode") or "USD"),
        "primary_url": str(((shop.get("primaryDomain") or {}).get("url")) or f"https://{shop_domain}"),
        "plan_name": plan_name,
        "plan_status": plan_status,
        "plan_is_paid": is_paid,
        "plan_is_studio": is_studio,
        "subscriptions_count": len(subs),
    }


async def fetch_shopify_products(shop_domain: str, access_token: str, first: int = 50) -> list[dict[str, Any]]:
    data = await shopify_graphql(shop_domain, access_token, PRODUCTS_QUERY, {"first": first})
    edges = ((data.get("products") or {}).get("edges")) or []
    items: list[dict[str, Any]] = []
    for edge in edges:
        node = edge.get("node") or {}
        min_p = ((node.get("priceRangeV2") or {}).get("minVariantPrice")) or {}
        cmp_p = ((node.get("compareAtPriceRange") or {}).get("maxVariantCompareAtPrice")) or {}
        feat_url = str(((node.get("featuredImage") or {}).get("url")) or "")
        imgs = [str((e.get("node") or {}).get("url") or "") for e in ((node.get("images") or {}).get("edges") or []) if (e.get("node") or {}).get("url")]
        if not feat_url and imgs:
            feat_url = imgs[0]
        items.append(
            {
                "product_gid": str(node.get("id") or ""),
                "handle": str(node.get("handle") or ""),
                "title": str(node.get("title") or "Untitled Product"),
                "vendor": str(node.get("vendor") or ""),
                "product_type": str(node.get("productType") or ""),
                "price": str(min_p.get("amount") or "0.00"),
                "compare_at_price": str(cmp_p.get("amount") or ""),
                "currency": str(min_p.get("currencyCode") or "USD"),
                "image_url": feat_url,
                "images": imgs,
                "tags": node.get("tags") or [],
                "description": str(node.get("description") or ""),
                "is_demo": False,
            }
        )
    return items


async def publish_video_to_shopify_product(
    shop_domain: str,
    access_token: str,
    *,
    product_gid: str,
    video_path: Path,
    alt_text: str,
) -> dict[str, Any]:
    """Upload a local 9:16 MP4 reel via Shopify stagedUploadsCreate + productCreateMedia."""
    file_size = video_path.stat().st_size
    filename = video_path.name

    staged_data = await shopify_graphql(
        shop_domain,
        access_token,
        STAGED_UPLOADS_CREATE,
        {
            "input": [
                {
                    "filename": filename,
                    "mimeType": "video/mp4",
                    "httpMethod": "POST",
                    "resource": "VIDEO",
                    "fileSize": str(file_size),
                }
            ]
        },
    )
    su = staged_data.get("stagedUploadsCreate") or {}
    if su.get("userErrors"):
        raise RuntimeError(f"stagedUploadsCreate errors: {su['userErrors']}")
    targets = su.get("stagedTargets") or []
    if not targets:
        raise RuntimeError("No staged upload target returned by Shopify")

    target = targets[0]
    upload_url = str(target.get("url") or "")
    resource_url = str(target.get("resourceUrl") or "")
    params = {p["name"]: p["value"] for p in (target.get("parameters") or []) if p.get("name")}

    raw_bytes = video_path.read_bytes()
    async with httpx.AsyncClient(timeout=45.0) as client:
        up_resp = await client.post(
            upload_url,
            data=params,
            files={"file": (filename, raw_bytes, "video/mp4")},
        )
        up_resp.raise_for_status()

    attach_data = await shopify_graphql(
        shop_domain,
        access_token,
        PRODUCT_CREATE_MEDIA,
        {
            "productId": product_gid,
            "media": [
                {
                    "originalSource": resource_url,
                    "alt": alt_text[:120],
                    "mediaContentType": "VIDEO",
                }
            ],
        },
    )
    pcm = attach_data.get("productCreateMedia") or {}
    if pcm.get("mediaUserErrors"):
        raise RuntimeError(f"productCreateMedia errors: {pcm['mediaUserErrors']}")
    media_list = pcm.get("media") or []
    media_id = str((media_list[0] if media_list else {}).get("id") or "")
    return {"shopify_media_id": media_id, "resource_url": resource_url}
