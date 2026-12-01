# KoldEmail CRM

The open-source GoHighLevel alternative: contacts, 2-way SMS + email + web chat, campaigns, workflows, an AI website builder, calendars, pipelines and review requests. One Python process + SQLite.

- **Hosted:** sign up at [app.koldemail.com](https://app.koldemail.com/signup)
- **Self-hosted:** download the [latest version](https://github.com/karston-cpu/openkold/archive/refs/heads/main.zip) and follow the quick start below. Free under the MIT license.
- Website: [koldemail.com](https://koldemail.com)

![KoldEmail CRM](assets/screenshot.png)

## Features

- **Contacts** — first/last name, phone, email, company, address, DOB, timezone, source, tags, DND, notes, tasks, activity timeline
- **Custom fields** — text, textarea, number, date, dropdown, checkbox, phone, email, URL; usable everywhere (filters, columns, imports, variables)
- **Smart lists & filters** — match ALL/ANY of rules like *is / contains / starts with / greater than / before / in the last N days / has tag / is empty*, on any standard or custom field; save as smart lists
- **CSV import wizard** — column mapping with auto-detect, create custom fields on the fly, duplicate handling (update / skip / create), tag every row, per-row error report, handles Excel quirks (BOM, `5551234567.0`, `;`/tab delimiters)
- **CSV export** — respects current filters / selection, includes custom fields and tags
- **Bulk actions** — select contacts (or *all* matching a filter) and send an SMS/email campaign, add to / remove from a workflow, tag/untag, add to a pipeline, edit a field, DND on/off, merge, export, delete
- **Bulk Actions history** — Contacts → Bulk Actions lists every import, campaign and bulk edit with live progress and results
- **Opportunities** — drag-and-drop pipelines with stages, deal values and won/lost tracking
- **Calendars** — public booking pages, availability, buffers, double-booking protection, confirmation texts, self-service cancel link
- **Google Calendar** — two-way: Google busy times block booking slots; bookings, reschedules and cancellations are written to Google
- **Email campaigns** — HTML email with automatic unsubscribe link (one-click List-Unsubscribe) and open tracking
- **Themes** — Graphite, Midnight and Light themes with 18 accent colors (or any custom color)
- **Variables (merge fields)** — `{{contact.first_name}}`, `{{contact.<custom_key>}}`, `{{location.name}}`, `{{user.first_name}}`, `{{right_now.day_of_week}}`… with fallbacks: `{{contact.first_name|there}}` or `{{contact.first_name | default: "there"}}`. Picker + live preview in every message box
- **2-way SMS** — Twilio (or Sendivo / generic webhook), conversation inbox, STOP/START compliance, auto-DNC
- **Campaigns** — audience by tag, smart list, selection or everyone; send now, schedule, or drip (N messages every M minutes); pause/resume; sent/failed/skipped/reply-rate stats
- **Workflows** — triggers: contact created, form submitted, tag added/removed, customer replied (optional keyword), manual. Actions: SMS, email, internal notification, wait, add/remove tag, update field, if/else, DND, note, task, AI reply, webhook. Stop-on-reply and re-entry settings, per-contact history
- **Forms** — webhook URL per form (HTML, Zapier, etc.), de-dupes contacts, maps custom fields, instant SMS auto-reply, CORS enabled
- **AI auto-reply** — bring your own OpenAI / Anthropic key
- **Sub-accounts & team** — agency → client accounts, account switcher, email-code login (no passwords)
- **Sites & Funnels** — AI (or template) writes a full website or landing-page funnel; block editor with live desktop/mobile preview, image uploads, themes; publish at `/s/<name>`; lead forms feed the CRM
- **Reputation** — review requests by SMS/email; 4–5★ go to your Google review link, lower ratings leave private feedback (note + tag + owner email)
- **Missed-call text back** — Twilio Voice: optional ring-your-cell-first, auto text to missed callers, *Missed Call* workflow trigger
- **Web chat widget** — "Text us" bubble for any website; creates the contact, lands in Conversations, instant SMS back
- **Your own email** — per sub-account Gmail / Workspace / Outlook / Zoho / any SMTP, IMAP reply sync, bounce handling, daily limits
- **Trigger links, quiet hours, spintax** — per-contact tracked links, sending windows per time zone, `{Hi|Hey}` variations
- **Import from HighLevel** — paste a read-only Private Integration token: contacts (tags, custom fields, opt-outs), pipelines + opportunities, calendars, trigger links, SMS templates, notes, message history; workflows as drafts; phone-number move plan. Safe to re-run, token never stored
- **Sendivo** — API key, number picker, delivery status, AI reply classification, signed webhooks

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
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Optional — Google Calendar OAuth app (can also be entered in Settings → Integrations) |

## Twilio

1. Settings → Phone & SMS: paste Account SID, Auth Token, phone number.
2. In Twilio, set the number's "A message comes in" webhook to `https://YOUR_DOMAIN/webhooks/sms/twilio` (POST).

## Google Calendar

1. In Google Cloud, enable the **Google Calendar API**.
2. In **Google Auth Platform**: app name + support email, audience **External**, then **Publish app** (Testing mode expires tokens after 7 days).
3. **Clients → Create client → Web application**, authorized redirect URI: `https://YOUR_DOMAIN/oauth/google/callback`.
4. Paste the client ID and secret in **Settings → Integrations** (agency admin), click **Connect Google Calendar**, then pick the Google calendar in each booking calendar's settings.

Until Google verifies the app, users see an "unverified app" screen once (Advanced → continue). Scopes: `calendar.events`, `calendar.readonly`, `openid email`.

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
