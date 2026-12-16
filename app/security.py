# -*- coding: utf-8 -*-
"""
Shopify 2026 security primitives (pure stdlib, battle-tested):
  - HS256 Session Token (App Bridge ID Token) verification (60s leeway)
  - Constant-time HMAC-SHA256 verification for GDPR compliance & app webhooks
  - OAuth query HMAC verification & strict myshopify.com domain validation
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from typing import Any
from urllib.parse import urlparse

SHOP_DOMAIN_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9-]*\.myshopify\.com$")


def sanitize_shop_domain(shop: str) -> str:
    s = (shop or "").strip().lower()
    s = s.replace("https://", "").replace("http://", "").split("/")[0]
    if SHOP_DOMAIN_RE.match(s):
        return s
    return ""


def shop_handle_from_domain(shop: str) -> str:
    clean = sanitize_shop_domain(shop)
    return clean.removesuffix(".myshopify.com") if clean else ""


def _b64url_decode(segment: str) -> bytes:
    pad = "=" * ((4 - len(segment) % 4) % 4)
    return base64.urlsafe_b64decode(segment + pad)


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def create_test_session_token(
    shop_domain: str,
    api_key: str,
    api_secret: str,
    sub: str = "1001",
    ttl_seconds: int = 300,
) -> str:
    now = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "iss": f"https://{shop_domain}/admin",
        "dest": f"https://{shop_domain}",
        "aud": api_key,
        "sub": sub,
        "exp": now + ttl_seconds,
        "nbf": now - 5,
        "iat": now,
        "jti": f"rp-{now}",
        "sid": f"sid-{now}",
    }
    signing_input = f"{_b64url_encode(json.dumps(header, separators=(',', ':')).encode())}.{_b64url_encode(json.dumps(payload, separators=(',', ':')).encode())}"
    sig = hmac.new(api_secret.encode("utf-8"), signing_input.encode("ascii"), hashlib.sha256).digest()
    return f"{signing_input}.{_b64url_encode(sig)}"


class SessionTokenError(ValueError):
    pass


def verify_session_token(
    token: str,
    api_key: str,
    api_secret: str,
    leeway_seconds: int = 60,
) -> dict[str, Any]:
    if not token or not api_key or not api_secret:
        raise SessionTokenError("Missing session token or Shopify app credentials")

    parts = token.strip().split(".")
    if len(parts) != 3:
        raise SessionTokenError("Malformed JWT structure")

    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        provided_sig = _b64url_decode(sig_b64)
    except Exception as exc:
        raise SessionTokenError("Unable to decode JWT segments") from exc

    if header.get("alg") != "HS256":
        raise SessionTokenError("Unsupported JWT algorithm")

    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    expected_sig = hmac.new(api_secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    if not hmac.compare_digest(expected_sig, provided_sig):
        raise SessionTokenError("Invalid JWT signature")

    now = time.time()
    exp = float(payload.get("exp") or 0)
    nbf = float(payload.get("nbf") or 0)
    if exp and now > exp + leeway_seconds:
        raise SessionTokenError("Session token expired")
    if nbf and now < nbf - leeway_seconds:
        raise SessionTokenError("Session token not yet valid")

    if str(payload.get("aud") or "") != api_key:
        raise SessionTokenError("Session token aud mismatch")

    dest = str(payload.get("dest") or "")
    iss = str(payload.get("iss") or "")
    dest_host = sanitize_shop_domain(urlparse(dest).netloc or dest)
    iss_host = sanitize_shop_domain(urlparse(iss).netloc or iss)
    if not dest_host or dest_host != iss_host:
        raise SessionTokenError("Invalid or mismatched shop domain in session token")

    payload["_shop"] = dest_host
    return payload


def verify_webhook_hmac(raw_body: bytes, hmac_header: str, api_secret: str) -> bool:
    if not raw_body or not hmac_header or not api_secret:
        return False
    digest = hmac.new(api_secret.encode("utf-8"), raw_body, hashlib.sha256).digest()
    computed = base64.b64encode(digest).decode("ascii")
    return hmac.compare_digest(computed, hmac_header.strip())


def compute_webhook_hmac(raw_body: bytes, api_secret: str) -> str:
    digest = hmac.new(api_secret.encode("utf-8"), raw_body, hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


def verify_oauth_hmac(query_params: dict[str, str], api_secret: str) -> bool:
    provided = (query_params.get("hmac") or "").strip().lower()
    if not provided or not api_secret:
        return False
    filtered = {k: v for k, v in query_params.items() if k not in ("hmac", "signature")}
    message = "&".join(f"{k}={filtered[k]}" for k in sorted(filtered.keys()))
    expected = hmac.new(api_secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, provided)
