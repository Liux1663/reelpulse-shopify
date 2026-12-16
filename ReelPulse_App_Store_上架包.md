# ReelPulse: AI Product Reels — Shopify App Store 上架包（独立隔离架构）

> **定位**：把任意 Shopify 商品图一键变成 9:16 竖屏 TikTok / Instagram Reels / 商品页高清视频广告，并提供 `\$79/月` Pro Studio 定制 AI 商业大片档位（直接把你的 19,507 Google Flow 积分变现为高频 SaaS 月费！）。
> **隔离架构**：独立 GitHub 仓库 + 独立 Render Docker 服务（自带 `ffmpeg`），与 `PulseGuard` / `LLMPulse` 内存完全隔离，零 OOM 风险，零受保护客户数据（Zero-PCD，`read_products,write_products,write_files`）。

---

## 一、独立生产环境 URL（部署至独立 Render 服务后生效）

| 配置项 | 值 |
|---|---|
| **App URL** | `https://reelpulse-shopify.onrender.com` |
| **Redirect URL** | `https://reelpulse-shopify.onrender.com/auth/callback` |
| **Health Check** | `https://reelpulse-shopify.onrender.com/health` |
| **Privacy Policy** | `https://reelpulse-shopify.onrender.com/privacy` |
| **Terms of Service** | `https://reelpulse-shopify.onrender.com/terms` |
| **Support URL** | `https://reelpulse-shopify.onrender.com/support` |
| **Screencast URL** | `https://reelpulse-shopify.onrender.com/screencast.mp4` |
| **Access Scopes** | `read_products,write_products,write_files` |
| **Webhooks** | `customers/data_request`, `customers/redact`, `shop/redact` -> `/webhooks/compliance`<br>`app/uninstalled` -> `/webhooks/app/uninstalled` |

---

## 二、Shopify App Store 英文上架文案

- **App Name**: `ReelPulse: AI Product Reels` (`27/30`)
- **App Card Subtitle**: `Turn Shopify products into 9:16 Reels & push video ads fast` (`59/62`)
- **App Introduction**: `Create 9:16 vertical product video ads in seconds and publish directly to Shopify product media.` (`96/100`)
- **App Details**:
  `ReelPulse helps Shopify merchants turn existing product images and pricing into scroll-stopping 9:16 vertical MP4 video ads in seconds. Choose from three DTC-ready templates, customize your opening hook and CTA, preview immediately in Shopify Admin, and push finished videos straight to your Shopify product media gallery with one click. Upgrade to Pro Studio for four bespoke cinematic AI commercials per month. Requests only product and file scopes with zero customer data access.`
- **5 Key Features**:
  1. `Render 9:16 vertical H.264 MP4 product ads directly from live Shopify SKUs`
  2. `Three high-converting DTC templates: Luxury Editorial, TikTok Hook & Promo`
  3. `1-click publish straight to Shopify Product Media via productCreateMedia`
  4. `Instant MP4 download for TikTok, Instagram Reels, Meta Ads & YouTube Shorts`
  5. `Pro Studio tier includes 4 bespoke cinematic AI commercial reels per month`
- **Search Terms**: `product video`, `ai reels`, `video ads`, `tiktok ads`, `shopify video`

---

## 三、Managed Pricing 3 档配置
- **Free** (`$0/month`, handle `free`): 3 instant 9:16 reels/month + full catalog sync + MP4 download
- **Growth** (`$29/month`, **7-day free trial**, handle `growth`): Unlimited 9:16 reels + 1-click Shopify Product Media push + all 3 templates
- **Pro Studio** (`$79/month`, **7-day free trial**, handle `pro-studio`): Everything in Growth + 4 custom-crafted cinematic AI commercial reels/month (48h turnaround)
