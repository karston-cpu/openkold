# OpenKold CRM

A self-hosted, open-source CRM for small businesses. Pipe leads in from any form, send SMS/email campaigns, and manage conversations — all on your own machine or VPS.

## Quick Start

### With Docker (recommended)

```bash
git clone https://github.com/YOUR_USERNAME/openkold.git
cd openkold
cp .env.example .env
# Edit .env with your settings
docker compose up -d
```

Open http://localhost:5000

### Without Docker

```bash
git clone https://github.com/YOUR_USERNAME/openkold.git
cd openkold
python -m venv .venv
source .venv/bin/activate  # or .venv\Scripts\activate on Windows
pip install -r requirements.txt
cp .env.example .env
# Edit .env
python app/app.py
```

## Features

- **Contacts** — store and organize leads
- **Campaigns** — send bulk SMS/email
- **Conversations** — two-way messaging inbox
- **Form Webhooks** — pipe leads in from any website form
- **Providers** — connect Twilio, Sendivo, SMTP, or any HTTP API
- **Self-hosted** — your data stays on your machine

## Form Webhook

Point any form at your instance:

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

## Providers

### SMS

| Provider | Setup |
|----------|-------|
| Twilio | `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_PHONE_NUMBER` |
| Sendivo | `SENDIVO_API_KEY`, `SENDIVO_BASE_URL` |
| Generic HTTP | `SMS_WEBHOOK_URL` — POST `{to, body}` |

### Email

| Provider | Setup |
|----------|-------|
| SMTP | `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS` |
| SendGrid | `SENDGRID_API_KEY` |
| Mailgun | `MAILGUN_API_KEY`, `MAILGUN_DOMAIN` |

## API

See [docs/API.md](docs/API.md)

## License

MIT
