# KoldEmail CRM

Self-hosted, open-source GoHighLevel-style CRM for direct outreach: contacts, 2-way SMS, bulk campaigns, workflows and forms. One Python process + SQLite. Your data stays on your server.

## Features

- **Contacts** — first/last name, phone, email, company, address, DOB, timezone, source, tags, DND, notes, tasks, activity timeline
- **Custom fields** — text, textarea, number, date, dropdown, checkbox, phone, email, URL; usable everywhere (filters, columns, imports, variables)
- **Smart lists & filters** — match ALL/ANY of rules like *is / contains / starts with / greater than / before / in the last N days / has tag / is empty*, on any standard or custom field; save as smart lists
- **CSV import wizard** — column mapping with auto-detect, create custom fields on the fly, duplicate handling (update / skip / create), tag every row, per-row error report, handles Excel quirks (BOM, `5551234567.0`, `;`/tab delimiters)
- **CSV export** — respects current filters / selection, includes custom fields and tags
- **Bulk actions** — tag/untag, add to workflow, send SMS, edit a field, DND on/off, export, delete — on a selection or *all* matching contacts
- **Variables (merge fields)** — `{{contact.first_name}}`, `{{contact.<custom_key>}}`, `{{location.name}}`, `{{user.first_name}}`, `{{right_now.day_of_week}}`… with fallbacks: `{{contact.first_name|there}}` or `{{contact.first_name | default: "there"}}`. Picker + live preview in every message box
- **2-way SMS** — Twilio (or Sendivo / generic webhook), conversation inbox, STOP/START compliance, auto-DNC
- **Campaigns** — audience by tag, smart list, selection or everyone; send now, schedule, or drip (N messages every M minutes); pause/resume; sent/failed/skipped/reply-rate stats
- **Workflows** — triggers: contact created, form submitted, tag added/removed, customer replied (optional keyword), manual. Actions: SMS, email, internal notification, wait, add/remove tag, update field, if/else, DND, note, task, AI reply, webhook. Stop-on-reply and re-entry settings, per-contact history
- **Forms** — webhook URL per form (HTML, Zapier, etc.), de-dupes contacts, maps custom fields, instant SMS auto-reply, CORS enabled
- **AI auto-reply** — bring your own OpenAI / Anthropic key
- **Sub-accounts & team** — agency → client accounts, account switcher, email-code login (no passwords)

## Quick start

```bash
git clone https://github.com/karston-cpu/openkold.git && cd openkold
cp .env.example .env          # set SECRET_KEY, SMTP_*, BASE_URL
docker compose up -d          # or: python -m venv .venv && pip install -r requirements.txt && python app/app.py
```

Open the app, create the first admin on `/setup`, then sign in with the emailed code.
Without `SMTP_HOST` the login code is printed to the server log.

**Run exactly one process.** Workflows, campaigns and imports run in background threads inside the app.
The server binds to `127.0.0.1:5000` by default (put nginx/Caddy in front); set `HOST=0.0.0.0` in containers.

### Environment

| Variable | Purpose |
|---|---|
| `SECRET_KEY` | Session signing key (auto-generated into `data/.secret_key` if unset) |
| `DATABASE_URL` | `sqlite:///data/koldemail.db` |
| `BASE_URL` | Public URL, e.g. `https://app.example.com` (webhook links, secure cookies) |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `SMTP_FROM` | Login codes, invites, workflow emails |
| `ALLOW_SIGNUP` | `false` to disable public registration (invite-only) |
| `HOST`, `PORT` | Bind address (default `127.0.0.1:5000`) |

## Twilio

1. Settings → Phone & SMS: paste Account SID, Auth Token, phone number.
2. In Twilio, set the number's "A message comes in" webhook to `https://YOUR_DOMAIN/webhooks/sms/twilio` (POST).

## API

Authenticate with the `X-API-Key` header (Settings → API).

| Endpoint | Method | Description |
|---|---|---|
| `/api/contacts` | GET | List. Params: `q`, `filters` (JSON list of `{field, operator, value}`), `match` (`all`/`any`), `page`, `per_page`, `sort`, `dir` |
| `/api/contacts` | POST | Create (`first_name`, `last_name`, `phone`, `email`, …, `tags`, `custom_fields`) — 409 on duplicate phone/email |
| `/api/contacts/:id` | GET / PATCH / DELETE | Read / update / delete |
| `/api/contacts/bulk` | POST | `action`: `add_tag`, `remove_tag`, `dnd`, `update_field`, `add_to_workflow`, `delete`; target `contact_ids` or `select_all` + filters |
| `/api/contacts/import/preview` → `/import/:id/start` → `/import/:id` | POST/POST/GET | CSV import with mapping + progress |
| `/api/contacts/export` | GET | CSV (same filter params) |
| `/api/fields`, `/api/custom-fields` | GET / POST | Field catalog, custom field CRUD |
| `/api/merge-fields`, `/api/merge-fields/preview` | GET / POST | Variable catalog and rendering |
| `/api/smart-lists`, `/api/tags`, `/api/templates` | CRUD | |
| `/api/campaigns` (+ `/send`, `/schedule`, `/pause`, `/analytics`) | | Campaigns |
| `/api/workflows` (+ `/logs`) | CRUD | Workflows |
| `/api/conversations`, `/api/conversations/:id/reply` | GET / POST | Inbox |
| `/api/forms/:key/submit` | POST (public) | Form submissions (JSON or form-encoded) |
| `/webhooks/sms/twilio` | POST (public) | Twilio inbound SMS |
| `/webhooks/sms/inbound/:api_key` | POST | Inbound SMS for other providers: `{from, body}` |

Filter operators: `is`, `is_not`, `contains`, `not_contains`, `starts_with`, `ends_with`, `is_empty`, `is_not_empty`, `gt`, `lt`, `before`, `after`, `in_last_days`, `more_than_days_ago`, `has_tag`, `not_has_tag`. Fields: any standard field, `tags`, `dnd`, `replied`, `created_at`, `updated_at`, `last_activity_at`, or `cf.<custom_key>`.

## Tests

```bash
pip install -r requirements.txt && python tests/test_app.py
```

## License

MIT
