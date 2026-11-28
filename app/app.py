import os
import re
import sqlite3
import secrets
import requests
from datetime import datetime, timezone
from functools import wraps
from flask import Flask, request, jsonify, render_template_string, redirect, g

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', secrets.token_hex(32))

DB_PATH = os.environ.get('DATABASE_URL', 'sqlite:///data/koldemail.db').replace('sqlite:///', '')
os.makedirs(os.path.dirname(DB_PATH) if os.path.dirname(DB_PATH) else 'data', exist_ok=True)

# --- Database ---

def db():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON')
    c.execute('PRAGMA journal_mode=WAL')
    return c

def init_db():
    c = db()
    c.executescript('''
    CREATE TABLE IF NOT EXISTS accounts (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      name TEXT NOT NULL,
      api_key TEXT UNIQUE NOT NULL,
      twilio_sid TEXT DEFAULT '',
      twilio_token TEXT DEFAULT '',
      twilio_phone TEXT DEFAULT '',
      sendivo_key TEXT DEFAULT '',
      sendivo_base TEXT DEFAULT '',
      sms_webhook_url TEXT DEFAULT '',
      auto_reply TEXT DEFAULT '',
      auto_reply_enabled INTEGER DEFAULT 0,
      active INTEGER DEFAULT 1,
      created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS contacts (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      account_id INTEGER NOT NULL,
      name TEXT DEFAULT '',
      phone TEXT DEFAULT '',
      email TEXT DEFAULT '',
      source TEXT DEFAULT '',
      created_at TEXT NOT NULL,
      FOREIGN KEY(account_id) REFERENCES accounts(id)
    );
    CREATE TABLE IF NOT EXISTS campaigns (
      id TEXT PRIMARY KEY,
      account_id INTEGER NOT NULL,
      name TEXT NOT NULL,
      message TEXT NOT NULL,
      status TEXT DEFAULT 'draft',
      sent_count INTEGER DEFAULT 0,
      created_at TEXT NOT NULL,
      FOREIGN KEY(account_id) REFERENCES accounts(id)
    );
    CREATE TABLE IF NOT EXISTS campaign_contacts (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      campaign_id TEXT NOT NULL,
      contact_id INTEGER NOT NULL,
      status TEXT DEFAULT 'pending',
      sent_at TEXT,
      FOREIGN KEY(campaign_id) REFERENCES campaigns(id),
      FOREIGN KEY(contact_id) REFERENCES contacts(id)
    );
    CREATE TABLE IF NOT EXISTS conversations (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      account_id INTEGER NOT NULL,
      contact_id INTEGER NOT NULL,
      last_message TEXT DEFAULT '',
      last_direction TEXT DEFAULT '',
      last_at TEXT,
      unread INTEGER DEFAULT 0,
      FOREIGN KEY(account_id) REFERENCES accounts(id),
      FOREIGN KEY(contact_id) REFERENCES contacts(id)
    );
    CREATE TABLE IF NOT EXISTS messages (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      conversation_id INTEGER NOT NULL,
      direction TEXT NOT NULL,
      body TEXT NOT NULL,
      sent_at TEXT NOT NULL,
      FOREIGN KEY(conversation_id) REFERENCES conversations(id)
    );
    CREATE TABLE IF NOT EXISTS forms (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      account_id INTEGER NOT NULL,
      form_key TEXT UNIQUE NOT NULL,
      name TEXT NOT NULL,
      auto_reply TEXT DEFAULT '',
      auto_reply_enabled INTEGER DEFAULT 0,
      created_at TEXT NOT NULL,
      FOREIGN KEY(account_id) REFERENCES accounts(id)
    );
    CREATE INDEX IF NOT EXISTS idx_contacts_account ON contacts(account_id);
    CREATE INDEX IF NOT EXISTS idx_contacts_phone ON contacts(phone);
    CREATE INDEX IF NOT EXISTS idx_conversations_account ON conversations(account_id);
    CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, sent_at);
    CREATE INDEX IF NOT EXISTS idx_forms_key ON forms(form_key);
    CREATE INDEX IF NOT EXISTS idx_accounts_key ON accounts(api_key);
    ''')
    c.commit()
    c.close()

init_db()

# --- Auth ---

def get_account():
    key = request.headers.get('X-API-Key') or request.args.get('api_key') or ''
    if not key:
        return None
    c = db()
    row = c.execute('SELECT * FROM accounts WHERE api_key=? AND active=1', (key,)).fetchone()
    c.close()
    return row

def require_auth(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        acct = get_account()
        if not acct:
            return jsonify({'error': 'Invalid or missing API key. Pass X-API-Key header.'}), 401
        g.account = acct
        return fn(*args, **kwargs)
    return wrapper

def require_admin(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        key = request.headers.get('X-Admin-Key') or request.args.get('admin_key') or ''
        admin_key = os.environ.get('ADMIN_KEY', '')
        if not admin_key or key != admin_key:
            return jsonify({'error': 'Invalid admin key'}), 403
        return fn(*args, **kwargs)
    return wrapper

# --- SMS Providers ---

class SMSProvider:
    def send(self, to, body):
        raise NotImplementedError

class TwilioSMS(SMSProvider):
    def __init__(self, sid, token, from_phone):
        self.sid = sid
        self.token = token
        self.from_phone = from_phone

    def send(self, to, body):
        if not all([self.sid, self.token, self.from_phone]):
            raise RuntimeError('Twilio not configured')
        r = requests.post(
            f'https://api.twilio.com/2010-04-01/Accounts/{self.sid}/Messages.json',
            auth=(self.sid, self.token),
            data={'To': to, 'From': self.from_phone, 'Body': body},
            timeout=30
        )
        return r.ok

class SendivoSMS(SMSProvider):
    def __init__(self, key, base_url):
        self.key = key
        self.base_url = base_url or 'https://app.sendivo.io/api/v1'

    def send(self, to, body):
        if not self.key:
            raise RuntimeError('Sendivo not configured')
        r = requests.post(
            f'{self.base_url}/sms',
            headers={'Authorization': f'Bearer {self.key}', 'Content-Type': 'application/json'},
            json={'to': to, 'message': body},
            timeout=30
        )
        return r.ok

class WebhookSMS(SMSProvider):
    def __init__(self, url):
        self.url = url

    def send(self, to, body):
        if not self.url:
            raise RuntimeError('SMS webhook not configured')
        r = requests.post(self.url, json={'to': to, 'body': body}, timeout=30)
        return r.ok

def get_sms_provider(account):
    if account['twilio_sid'] and account['twilio_token'] and account['twilio_phone']:
        return TwilioSMS(account['twilio_sid'], account['twilio_token'], account['twilio_phone'])
    if account['sendivo_key']:
        return SendivoSMS(account['sendivo_key'], account['sendivo_base'])
    if account['sms_webhook_url']:
        return WebhookSMS(account['sms_webhook_url'])
    return None

# --- Helpers ---

def now_iso():
    return datetime.now(timezone.utc).isoformat()

def normalize_phone(p):
    d = re.sub(r'\D', '', p or '')
    if len(d) == 10:
        d = '1' + d
    return '+' + d if len(d) == 11 and d.startswith('1') else ''

def get_or_create_conversation(c, account_id, contact_id):
    row = c.execute('SELECT * FROM conversations WHERE account_id=? AND contact_id=?', (account_id, contact_id)).fetchone()
    if row:
        return row
    c.execute('INSERT INTO conversations(account_id, contact_id, last_at) VALUES (?, ?, ?)', (account_id, contact_id, now_iso()))
    return c.execute('SELECT * FROM conversations WHERE id=last_insert_rowid()').fetchone()

# --- Admin API ---

@app.post('/api/admin/accounts')
@require_admin
def create_account():
    d = request.json or {}
    name = d.get('name', '').strip()
    if not name:
        return jsonify({'error': 'Name required'}), 400
    api_key = 'ok_' + secrets.token_urlsafe(24)
    c = db()
    c.execute('''INSERT INTO accounts(name, api_key, twilio_sid, twilio_token, twilio_phone,
                 sendivo_key, sendivo_base, sms_webhook_url, auto_reply, auto_reply_enabled, created_at)
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
              (name, api_key,
               d.get('twilio_sid', ''), d.get('twilio_token', ''), d.get('twilio_phone', ''),
               d.get('sendivo_key', ''), d.get('sendivo_base', ''), d.get('sms_webhook_url', ''),
               d.get('auto_reply', ''), 1 if d.get('auto_reply') else 0,
               now_iso()))
    c.commit()
    acct = c.execute('SELECT * FROM accounts WHERE api_key=?', (api_key,)).fetchone()
    c.close()
    return jsonify({'account': dict(acct)}), 201

@app.get('/api/admin/accounts')
@require_admin
def list_accounts():
    c = db()
    rows = c.execute('SELECT id, name, api_key, twilio_phone, active, created_at FROM accounts ORDER BY id').fetchall()
    c.close()
    return jsonify({'accounts': [dict(r) for r in rows]})

@app.patch('/api/admin/accounts/<int:account_id>')
@require_admin
def update_account(account_id):
    d = request.json or {}
    allowed = ['name', 'twilio_sid', 'twilio_token', 'twilio_phone', 'sendivo_key', 'sendivo_base',
               'sms_webhook_url', 'auto_reply', 'auto_reply_enabled', 'active']
    updates = []
    vals = []
    for k in allowed:
        if k in d:
            updates.append(f'{k}=?')
            vals.append(d[k])
    if not updates:
        return jsonify({'error': 'No valid fields'}), 400
    vals.append(account_id)
    c = db()
    c.execute(f'UPDATE accounts SET {",".join(updates)} WHERE id=?', vals)
    c.commit()
    acct = c.execute('SELECT * FROM accounts WHERE id=?', (account_id,)).fetchone()
    c.close()
    return jsonify({'account': dict(acct)})

# --- Account Info ---

@app.get('/api/me')
@require_auth
def me():
    a = g.account
    return jsonify({'id': a['id'], 'name': a['name'], 'twilio_phone': a['twilio_phone'],
                    'auto_reply_enabled': bool(a['auto_reply_enabled'])})

# --- Contacts API ---

@app.get('/api/contacts')
@require_auth
def list_contacts():
    c = db()
    rows = c.execute('SELECT * FROM contacts WHERE account_id=? ORDER BY created_at DESC LIMIT 200',
                     (g.account['id'],)).fetchall()
    c.close()
    return jsonify({'contacts': [dict(r) for r in rows]})

@app.post('/api/contacts')
@require_auth
def create_contact():
    d = request.json or request.form
    name = d.get('name', '').strip()
    phone = normalize_phone(d.get('phone', ''))
    email = d.get('email', '').strip()
    source = d.get('source', 'manual')
    c = db()
    c.execute('INSERT INTO contacts(account_id, name, phone, email, source, created_at) VALUES (?, ?, ?, ?, ?, ?)',
              (g.account['id'], name, phone, email, source, now_iso()))
    c.commit()
    cid = c.execute('SELECT last_insert_rowid()').fetchone()[0]
    c.close()
    return jsonify({'id': cid}), 201

# --- Form Webhooks ---

@app.post('/api/forms/<form_key>/submit')
def form_submit(form_key):
    c = db()
    form = c.execute('SELECT f.*, a.auto_reply as acct_auto_reply, a.auto_reply_enabled as acct_auto_reply_enabled FROM forms f JOIN accounts a ON a.id=f.account_id WHERE f.form_key=?', (form_key,)).fetchone()
    if not form:
        c.close()
        return jsonify({'error': 'Form not found'}), 404
    account_id = form['account_id']
    d = request.json or request.form
    name = d.get('name', d.get('full_name', '')).strip()
    phone = normalize_phone(d.get('phone', d.get('phone_number', '')))
    email = d.get('email', d.get('email_address', '')).strip()
    message = d.get('message', d.get('body', '')).strip()
    source = f'form:{form_key}'
    c.execute('INSERT INTO contacts(account_id, name, phone, email, source, created_at) VALUES (?, ?, ?, ?, ?, ?)',
              (account_id, name, phone, email, source, now_iso()))
    contact_id = c.execute('SELECT last_insert_rowid()').fetchone()[0]
    if message:
        conv = get_or_create_conversation(c, account_id, contact_id)
        c.execute('UPDATE conversations SET last_message=?, last_direction=?, last_at=?, unread=1 WHERE id=?',
                  (message, 'inbound', now_iso(), conv['id']))
        c.execute('INSERT INTO messages(conversation_id, direction, body, sent_at) VALUES (?, ?, ?, ?)',
                  (conv['id'], 'inbound', message, now_iso()))
    c.commit()
    # Auto-reply if enabled
    auto_reply = form['auto_reply'] or form['acct_auto_reply']
    auto_reply_enabled = form['auto_reply_enabled'] or form['acct_auto_reply_enabled']
    if auto_reply and auto_reply_enabled and phone:
        acct = c.execute('SELECT * FROM accounts WHERE id=?', (account_id,)).fetchone()
        sms = get_sms_provider(acct)
        if sms:
            try:
                sms.send(phone, auto_reply)
            except Exception:
                pass
    c.close()
    if request.headers.get('Content-Type', '').startswith('application/json'):
        return jsonify({'ok': True, 'contact_id': contact_id})
    return redirect(d.get('redirect', '/'))

# --- Forms Management ---

@app.get('/api/forms')
@require_auth
def list_forms():
    c = db()
    rows = c.execute('SELECT * FROM forms WHERE account_id=? ORDER BY created_at DESC', (g.account['id'],)).fetchall()
    c.close()
    base = os.environ.get('BASE_URL', request.host_url.rstrip('/'))
    return jsonify({'forms': [{**dict(r), 'url': f'{base}/api/forms/{r["form_key"]}/submit'} for r in rows]})

@app.post('/api/forms')
@require_auth
def create_form():
    d = request.json or {}
    name = d.get('name', '').strip()
    if not name:
        return jsonify({'error': 'Name required'}), 400
    form_key = secrets.token_urlsafe(8)
    c = db()
    c.execute('INSERT INTO forms(account_id, form_key, name, auto_reply, auto_reply_enabled, created_at) VALUES (?, ?, ?, ?, ?, ?)',
              (g.account['id'], form_key, name, d.get('auto_reply', ''), 1 if d.get('auto_reply') else 0, now_iso()))
    c.commit()
    c.close()
    base = os.environ.get('BASE_URL', request.host_url.rstrip('/'))
    return jsonify({'form_key': form_key, 'url': f'{base}/api/forms/{form_key}/submit'}), 201

# --- Campaigns ---

@app.get('/api/campaigns')
@require_auth
def list_campaigns():
    c = db()
    rows = c.execute('SELECT * FROM campaigns WHERE account_id=? ORDER BY created_at DESC LIMIT 50',
                     (g.account['id'],)).fetchall()
    c.close()
    return jsonify({'campaigns': [dict(r) for r in rows]})

@app.post('/api/campaigns')
@require_auth
def create_campaign():
    d = request.json or {}
    name = d.get('name', '').strip()
    message = d.get('message', '').strip()
    contact_ids = d.get('contact_ids', [])
    if not name or not message:
        return jsonify({'error': 'Name and message required'}), 400
    cid = secrets.token_hex(8)
    c = db()
    c.execute('INSERT INTO campaigns(id, account_id, name, message, status, created_at) VALUES (?, ?, ?, ?, ?, ?)',
              (cid, g.account['id'], name, message, 'draft', now_iso()))
    for contact_id in contact_ids:
        c.execute('INSERT INTO campaign_contacts(campaign_id, contact_id) VALUES (?, ?)', (cid, contact_id))
    c.commit()
    c.close()
    return jsonify({'id': cid}), 201

@app.post('/api/campaigns/<campaign_id>/send')
@require_auth
def send_campaign(campaign_id):
    sms = get_sms_provider(g.account)
    if not sms:
        return jsonify({'error': 'No SMS provider configured for this account'}), 503
    c = db()
    camp = c.execute('SELECT * FROM campaigns WHERE id=? AND account_id=?', (campaign_id, g.account['id'])).fetchone()
    if not camp:
        c.close()
        return jsonify({'error': 'Not found'}), 404
    rows = c.execute('''SELECT cc.*, ct.phone, ct.name FROM campaign_contacts cc
                        JOIN contacts ct ON ct.id = cc.contact_id
                        WHERE cc.campaign_id=? AND cc.status=?''', (campaign_id, 'pending')).fetchall()
    sent = 0
    for row in rows:
        try:
            if row['phone']:
                sms.send(row['phone'], camp['message'])
                c.execute('UPDATE campaign_contacts SET status=?, sent_at=? WHERE id=?', ('sent', now_iso(), row['id']))
                sent += 1
        except Exception as e:
            c.execute('UPDATE campaign_contacts SET status=? WHERE id=?', (f'failed: {e}', row['id']))
    c.execute('UPDATE campaigns SET status=?, sent_count=? WHERE id=?', ('sent', sent, campaign_id))
    c.commit()
    c.close()
    return jsonify({'sent': sent})

# --- Conversations ---

@app.get('/api/conversations')
@require_auth
def list_conversations():
    c = db()
    rows = c.execute('''SELECT cv.*, ct.name, ct.phone FROM conversations cv
                        JOIN contacts ct ON ct.id = cv.contact_id
                        WHERE cv.account_id=? ORDER BY cv.last_at DESC LIMIT 100''',
                     (g.account['id'],)).fetchall()
    c.close()
    return jsonify({'conversations': [dict(r) for r in rows]})

@app.get('/api/conversations/<int:conv_id>')
@require_auth
def get_conversation(conv_id):
    c = db()
    conv = c.execute('''SELECT cv.*, ct.name, ct.phone FROM conversations cv
                        JOIN contacts ct ON ct.id = cv.contact_id
                        WHERE cv.id=? AND cv.account_id=?''', (conv_id, g.account['id'])).fetchone()
    if not conv:
        c.close()
        return jsonify({'error': 'Not found'}), 404
    msgs = c.execute('SELECT * FROM messages WHERE conversation_id=? ORDER BY sent_at', (conv_id,)).fetchall()
    c.execute('UPDATE conversations SET unread=0 WHERE id=?', (conv_id,))
    c.commit()
    c.close()
    return jsonify({'conversation': dict(conv), 'messages': [dict(m) for m in msgs]})

@app.post('/api/conversations/<int:conv_id>/reply')
@require_auth
def reply_conversation(conv_id):
    body = (request.json or {}).get('body', '').strip()
    if not body:
        return jsonify({'error': 'Body required'}), 400
    c = db()
    conv = c.execute('''SELECT cv.*, ct.phone FROM conversations cv
                        JOIN contacts ct ON ct.id = cv.contact_id
                        WHERE cv.id=? AND cv.account_id=?''', (conv_id, g.account['id'])).fetchone()
    if not conv:
        c.close()
        return jsonify({'error': 'Not found'}), 404
    sms = get_sms_provider(g.account)
    if sms and conv['phone']:
        sms.send(conv['phone'], body)
    c.execute('INSERT INTO messages(conversation_id, direction, body, sent_at) VALUES (?, ?, ?, ?)',
              (conv_id, 'outbound', body, now_iso()))
    c.execute('UPDATE conversations SET last_message=?, last_direction=?, last_at=? WHERE id=?',
              (body, 'outbound', now_iso(), conv_id))
    c.commit()
    c.close()
    return jsonify({'ok': True})

# --- Twilio Webhook (per-account) ---

@app.post('/webhooks/sms/twilio')
def twilio_webhook():
    from_num = request.form.get('From', '')
    to_num = request.form.get('To', '')
    body = request.form.get('Body', '')
    phone = normalize_phone(from_num)
    to_phone = normalize_phone(to_num)
    c = db()
    acct = c.execute('SELECT * FROM accounts WHERE twilio_phone=? AND active=1', (to_phone,)).fetchone()
    if not acct:
        acct = c.execute('SELECT * FROM accounts WHERE twilio_phone LIKE ? AND active=1', (f'%{to_phone[-10:]}',)).fetchone()
    if not acct:
        c.close()
        return '<?xml version="1.0" encoding="UTF-8"?><Response></Response>', 200, {'Content-Type': 'text/xml'}
    account_id = acct['id']
    contact = c.execute('SELECT * FROM contacts WHERE account_id=? AND phone=?', (account_id, phone)).fetchone()
    if not contact:
        c.execute('INSERT INTO contacts(account_id, name, phone, source, created_at) VALUES (?, ?, ?, ?, ?)',
                  (account_id, '', phone, 'sms-inbound', now_iso()))
        contact_id = c.execute('SELECT last_insert_rowid()').fetchone()[0]
    else:
        contact_id = contact['id']
    conv = get_or_create_conversation(c, account_id, contact_id)
    c.execute('UPDATE conversations SET last_message=?, last_direction=?, last_at=?, unread=1 WHERE id=?',
              (body, 'inbound', now_iso(), conv['id']))
    c.execute('INSERT INTO messages(conversation_id, direction, body, sent_at) VALUES (?, ?, ?, ?)',
              (conv['id'], 'inbound', body, now_iso()))
    c.commit()
    c.close()
    return '<?xml version="1.0" encoding="UTF-8"?><Response></Response>', 200, {'Content-Type': 'text/xml'}

# --- Health ---

@app.get('/health')
def health():
    return jsonify({'ok': True, 'service': 'koldemail', 'time': now_iso()})

# --- Minimal UI ---

@app.get('/')
def index():
    return render_template_string(INDEX_HTML)

INDEX_HTML = '''<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>KoldEmail CRM CRM</title>
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body { font-family: system-ui, -apple-system, sans-serif; background: #0a0c12; color: #e4e7ef; }
    .container { max-width: 900px; margin: 0 auto; padding: 40px 20px; }
    h1 { color: #8c72f5; text-align: center; margin-bottom: 10px; }
    .subtitle { text-align: center; color: #a5aec0; margin-bottom: 30px; }
    .card { background: #121622; border: 1px solid #ffffff17; border-radius: 12px; padding: 20px; margin-bottom: 20px; }
    .card h2 { margin-bottom: 15px; font-size: 18px; color: #8c72f5; }
    code { background: #0b0e17; padding: 2px 8px; border-radius: 6px; font-size: 14px; }
    pre { background: #0b0e17; padding: 15px; border-radius: 8px; overflow-x: auto; margin: 10px 0; }
    pre code { padding: 0; background: none; }
    a { color: #8c72f5; }
  </style>
</head>
<body>
  <div class="container">
    <h1>KoldEmail CRM CRM</h1>
    <p class="subtitle">Self-hosted CRM with SMS campaigns, conversations, and form webhooks.</p>
    <div class="card">
      <h2>API Access</h2>
      <p>Use the <code>X-API-Key</code> header with your account's API key.</p>
      <pre><code>curl -H "X-API-Key: YOUR_API_KEY" https://your-domain.com/api/contacts</code></pre>
    </div>
    <div class="card">
      <h2>Form Webhook</h2>
      <p>Point any form to:</p>
      <pre><code>POST /api/forms/YOUR_FORM_KEY/submit</code></pre>
      <p>Fields: <code>name</code>, <code>phone</code>, <code>email</code>, <code>message</code></p>
    </div>
    <div class="card">
      <h2>Twilio Webhook</h2>
      <p>Set your Twilio phone number's webhook to:</p>
      <pre><code>POST https://your-domain.com/webhooks/sms/twilio</code></pre>
      <p>Each account uses its own Twilio number. Inbound SMS routes to the right account automatically.</p>
    </div>
    <div class="card">
      <h2>Multi-Account</h2>
      <p>Each sub-account gets its own API key and its own Twilio/Sendivo/SMS webhook settings. Contacts, campaigns, and conversations are fully isolated per account.</p>
    </div>
    <div class="card">
      <h2>Documentation</h2>
      <p><a href="https://github.com/YOUR_USERNAME/koldemail">GitHub</a> for full docs and setup.</p>
    </div>
  </div>
</body>
</html>'''

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=False)
