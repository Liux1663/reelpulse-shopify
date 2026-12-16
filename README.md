# ReelPulse: AI Product Reels (Standalone Shopify App)

Turn any Shopify product into a ready-to-post **9:16 vertical video ad** for TikTok, Instagram Reels, and Shopify Product Media in seconds — powered by single-threaded low-RAM FFmpeg rendering inside an isolated Docker container, plus a **Pro Studio (`$79/mo`)** tier for bespoke cinematic AI commercials.

## Architecture & Compliance
- **Isolated Runtime**: Runs on its own dedicated Render Docker Web Service (`ffmpeg` + `python:3.12-slim`) so video encoding never shares memory with `PulseGuard` or `LLMPulse`.
- **Shopify 2026 App Store Ready**:
  - App Bridge v4 (`https://cdn.shopify.com/shopifycloud/app-bridge.js`)
  - Zero-cookie HS256 Session Token verification (`60s` leeway + `401 X-Shopify-Retry-Invalid-Session-Request: 1`)
  - Mandatory RFC 8693 Expiring Offline Token Exchange (`expiring=1`) + automatic 401/403 re-exchange
  - Zero Protected Customer Data scopes (`read_products,write_products,write_files` only)
  - Shopify Managed Pricing (`Free` 3 reels/mo · `Growth $29/mo` unlimited · `Pro Studio $79/mo` + 4 custom cinematic AI ads/mo)
  - Mandatory GDPR Webhooks (`/webhooks/compliance`, `/webhooks/app/uninstalled`) purging both SQLite records and rendered MP4 files on disk.

## Run Compliance & FFmpeg Rendering Suite
```bash
python tests/test_reelpulse_compliance.py
```
