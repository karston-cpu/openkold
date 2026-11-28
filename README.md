# KoldEmail CRM CRM

Self-hosted, open-source CRM for small businesses. SMS campaigns, 2-way conversations, form webhooks. Your data stays on your machine.

[![Deploy on Railway](https://railway.app/button.svg)](https://railway.app/template/koldemail)
[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/karston-cpu/koldemail)

## Features

- 📇 **Contacts** — store and organize leads
- 📤 **SMS Campaigns** — bulk SMS via Twilio or Sendivo
- 💬 **2-Way Conversations** — reply to leads directly
- 🔗 **Form Webhooks** — pipe leads in from any form
- 👥 **Sub-Accounts** — multiple clients, each with their own Twilio number
- 🔒 **Self-Hosted** — SQLite database, no external service required

## Quick Start

### Docker (recommended)

```bash
git clone https://github.com/karston-cpu/koldemail.git
cd koldemail
cp .env.example .env
# Edit .env with your Twilio credentials
docker compose up -d
```

Open http://localhost:5000

### Without Docker

```bash
git clone https://github.com/karston-cpu/koldemail.git
cd koldemail
python -m venv .venv
source .venv/bin/activate  # or .venv\Scripts\activate on Windows
pip install -r requirements.txt
cp .env.example .env
python app/app.py
```

## Form Webhooks

Point any form to your instance:

```html
<form action="https://your-domain.com/api/forms/YOUR_FORM_KEY/submit" method="POST">
  <input name="name" placeholder="Name">
  <input name="phone" placeholder="Phone">
  <input name="email" placeholder="Email">
  <textarea name="message"></textarea>
  <button>Send</button>
</form>
```

Works with WordPress, Carrd, Webflow, Framer, Tally, Typeform, Zapier, and plain HTML.

## Sub-Accounts

Each account gets its own API key and Twilio settings. Create accounts via the admin API:

```bash
curl -X POST https://your-domain.com/api/admin/accounts \
  -H "X-Admin-Key: YOUR_ADMIN_KEY" \
  -H "Content-Type: application/json" \
  -d '{"name": "My Client", "twilio_sid": "AC...", "twilio_token": "...", "twilio_phone": "+15551234567"}'
```

## Twilio Setup

1. Get a Twilio phone number
2. Set the webhook URL to `https://your-domain.com/webhooks/sms/twilio`
3. Add your credentials to `.env`

## API

| Endpoint | Method | Auth | Description |
|----------|--------|------|-------------|
| `/api/contacts` | GET/POST | API Key | List or create contacts |
| `/api/campaigns` | GET/POST | API Key | List or create campaigns |
| `/api/campaigns/:id/send` | POST | API Key | Send a campaign |
| `/api/conversations` | GET | API Key | List conversations |
| `/api/conversations/:id` | GET | API Key | Get conversation with messages |
| `/api/conversations/:id/reply` | POST | API Key | Reply to a conversation |
| `/api/forms` | GET/POST | API Key | List or create forms |
| `/api/forms/:key/submit` | POST | None | Public form submission |
| `/api/admin/accounts` | GET/POST | Admin Key | Manage accounts |
| `/webhooks/sms/twilio` | POST | None | Twilio inbound SMS |

## License

MIT
