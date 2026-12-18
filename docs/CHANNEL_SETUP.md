# Channel Configuration Guide

Unison lets **Owner/Admin** users configure all 7 channels directly in the browser under **Channels → Configure**. Credentials are encrypted at rest with **Fernet** (`ChannelAccount.encrypted_credentials`) and masked on read.

> **Production requirement:** Provider webhooks (Meta, Twilio, TikTok, email parse) require a **public HTTPS URL** (e.g., `https://inbox.yourdomain.com/webhooks/...`). Replace `http://127.0.0.1:8001` with your deployed domain when pasting URLs into provider dashboards.

---

## 1. Website Chat *(Live out of the box)*
- Click **Channels → Website Chat → Configure**.
- Copy the **Website Embed Script** and paste it before `</body>` on your site:
  ```html
  <script src="https://inbox.yourdomain.com/static/widget/socify-widget.js"></script>
  ```
- Test immediately at `/widget-demo`.

## 2. Email
- **Outbound (SMTP):** Enter `From Email`, `SMTP Host`, `SMTP Port` (`587` TLS), `SMTP Username`, and `SMTP Password` (for Gmail/Workspace, use an App Password).
- **Inbound (IMAP polling):** Optionally enter `IMAP Host` (e.g., `imap.gmail.com`), `IMAP Username`, and `IMAP Password`, then trigger polling via `POST /api/email/poll-imap` or schedule a cron/worker task.
- **Inbound (Webhook):** If using SendGrid Inbound Parse / Postmark / Mailgun, point the parse webhook to `/webhooks/email` signed with `EMAIL_WEBHOOK_SECRET`.

## 3. WhatsApp Business Platform (Cloud API)
1. In [Meta Developers](https://developers.facebook.com/), create a **Business App** and add the **WhatsApp** product.
2. Copy **Phone Number ID**, **WhatsApp Business Account ID**, a **Permanent System User Access Token**, and your **Meta App Secret** into **Channels → WhatsApp → Configure**.
3. Under **WhatsApp → Configuration → Webhook**, paste the **Callback URL** (`https://.../webhooks/whatsapp`) and **Verify Token**, then subscribe to `messages`.
4. Note: Free-form replies are restricted to the **24-hour customer service window**; Unison automatically prompts for approved templates outside that window.

## 4. Instagram DMs
1. Link an **Instagram Professional / Business** account to a Facebook Page in Meta Business Suite.
2. Add **Instagram Messaging** to your Meta App and request `instagram_manage_messages` (App Review required for production).
3. Enter **Instagram Account / Page ID**, **Access Token**, and **Meta App Secret** in **Channels → Instagram DMs → Configure**.
4. Configure `/webhooks/instagram` + Verify Token in Meta Developers and subscribe to `messages`.

## 5. Facebook Messenger
1. Add the **Messenger** product in your Meta App and link your Facebook Page.
2. Generate a **Page Access Token** and enter it with your **Page ID** and **Meta App Secret** in **Channels → Messenger → Configure**.
3. Point the Meta webhook to `/webhooks/messenger` + Verify Token and subscribe to `messages` and `messaging_postbacks`.

## 6. Voice Calls (WebRTC + Telephony)
1. Create a **Twilio** (or Telnyx) account and provision a voice-capable phone number.
2. Enter **Account SID**, **Auth Token**, **Phone Number (E.164)**, and optionally **API Key SID / Secret** and **TwiML App SID** in **Channels → Voice → Configure**.
3. Real-time audio stays off the Redis text queue; call metadata, duration, and transcripts appear in the customer timeline and **Calls** view.
4. For live in-browser PSTN audio, install the `twilio` Python SDK to mint `VoiceGrant` JWTs and embed the Twilio Voice JS SDK.

## 7. TikTok (Official API / BSP Only)
1. Check regional/account eligibility and apply for the **TikTok Business Messaging API** or an approved **BSP partner**.
2. Do **not** use unofficial scrapers or browser automation (high risk of permanent account bans).
3. Once approved, paste **TikTok Business ID**, **Access Token**, **Client Key**, and **Webhook Signing Secret** in **Channels → TikTok → Configure**, and point the webhook to `/webhooks/tiktok`.
