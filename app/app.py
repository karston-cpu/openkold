import os
import re
import json
import sqlite3
import hashlib
import secrets
import smtplib
import requests
from datetime import datetime, timezone
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from functools import wraps
from flask import Flask, request, jsonify, render_template_string, redirect

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', secrets.token_hex(32))

DB_PATH = os.environ.get('DATABASE_URL', 'sqlite:///data/openkold.db').replace('sqlite:///', '')
os.makedirs(os.path.dirname(DB_PATH) if os.path.dirname(DB_PATH) else 'data', exist_ok=True)

# --- Database ---

def db():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON')
    return c

def init_db():
    c = db()
    c.executescript('''
    CREATE TABLE IF NOT EXISTS contacts (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      name TEXT DEFAULT '',
      phone TEXT DEFAULT '',
      email TEXT DEFAULT '',
      source TEXT DEFAULT '',
      created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS campaigns (
      id TEXT PRIMARY KEY,
      name TEXT NOT NULL,
      message TEXT NOT NULL,
      status TEXT DEFAULT 'draft',
      sent_count INTEGER DEFAULT 0,
      created_at TEXT NOT NULL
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
      contact_id INTEGER NOT NULL,
      last_message TEXT DEFAULT '',
      last_direction TEXT DEFAULT '',
      last_at TEXT,
      unread INTEGER DEFAULT 0,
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
      form_key TEXT UNIQUE NOT NULL,
      name TEXT NOT NULL,
      fields TEXT DEFAULT '["name","phone","email","message"]',
      created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_contacts_phone ON contacts(phone);
    CREATE INDEX IF NOT EXISTS idx_contacts_email ON contacts(email);
    CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, sent_at);
    ''')
    c.commit()
    c.close()

init_db()

# --- Providers ---

class SMSProvider:
    def send(self, to, body):
        raise NotImplementedError

class TwilioSMS(SMSProvider):
    def send(self, to, body):
        sid = os.environ.get('TWILIO_ACCOUNT_SID')
        token = os.environ.get('TWILIO_AUTH_TOKEN')
        from_num = os.environ.get('TWILIO_PHONE_NUMBER')
        if not all([sid, token, from_num]):
            raise RuntimeError('Twilio not configured')
        r = requests.post(
            f'https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json',
            auth=(sid, token),
            data={'To': to, 'From': from_num, 'Body': body},
            timeout=30
        )
        return r.ok

class SendivoSMS(SMSProvider):
    def send(self, to, body):
        key = os.environ.get('SENDIVO_API_KEY')
        base = os.environ.get('SENDIVO_BASE_URL', 'https://app.sendivo.io/api/v1')
        if not key:
            raise RuntimeError('Sendivo not configured')
        r = requests.post(
            f'{base}/sms',
            headers={'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'},
            json={'to': to, 'message': body},
            timeout=30
        )
        return r.ok

class WebhookSMS(SMSProvider):
    def send(self, to, body):
        url = os.environ.get('SMS_WEBHOOK_URL')
        if not url:
            raise RuntimeError('SMS webhook not configured')
        r = requests.post(url, json={'to': to, 'body': body}, timeout=30)
        return r.ok

class EmailProvider:
    def send(self, to, subject, body):
        raise NotImplementedError

class SMTPEmail(EmailProvider):
    def send(self, to, subject, body):
        host = os.environ.get('SMTP_HOST')
        port = int(os.environ.get('SMTP_PORT', 587))
        user = os.environ.get('SMTP_USER')
        password = os.environ.get('SMTP_PASS')
        from_addr = os.environ.get('SMTP_FROM', user)
        if not all([host, user, password]):
            raise RuntimeError('SMTP not configured')
        msg = MIMEMultipart()
        msg['From'] = from_addr
        msg['To'] = to
        msg['Subject'] = subject
        msg.attach(MIMEText(body, 'plain'))
        with smtplib.SMTP(host, port) as s:
            s.starttls()
            s.login(user, password)
            s.send_message(msg)
        return True

class SendGridEmail(EmailProvider):
    def send(self, to, subject, body):
        key = os.environ.get('SENDGRID_API_KEY')
        if not key:
            raise RuntimeError('SendGrid not configured')
        r = requests.post(
            'https://api.sendgrid.com/v3/mail/send',
            headers={'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'},
            json={'personalizations': [{'to': [{'email': to}]}],
                  'from': {'email': os.environ.get('SMTP_FROM', 'noreply@example.com')},
                  'subject': subject,
                  'content': [{'type': 'text/plain', 'value': body}]},
            timeout=30
        )
        return r.ok

def get_sms_provider():
    if os.environ.get('TWILIO_ACCOUNT_SID'):
        return TwilioSMS()
    if os.environ.get('SENDIVO_API_KEY'):
        return SendivoSMS()
    if os.environ.get('SMS_WEBHOOK_URL'):
        return WebhookSMS()
    return None

def get_email_provider():
    if os.environ.get('SENDGRID_API_KEY'):
        return SendGridEmail()
    if os.environ.get('SMTP_HOST'):
        return SMTPEmail()
    return None

# --- Helpers ---

def now_iso():
    return datetime.now(timezone.utc).isoformat()

def normalize_phone(p):
    d = re.sub(r'\D', '', p or '')
    if len(d) == 10:
        d = '1' + d
    return '+' + d if len(d) == 11 and d.startswith('1') else ''

def get_or_create_conversation(c, contact_id):
    row = c.execute('SELECT * FROM conversations WHERE contact_id=?', (contact_id,)).fetchone()
    if row:
        return row
    c.execute('INSERT INTO conversations(contact_id, last_at) VALUES (?, ?)', (contact_id, now_iso()))
    return c.execute('SELECT * FROM conversations WHERE id=last_insert_rowid()').fetchone()

# --- Routes ---

@app.get('/')
def index():
    return render_template_string(INDEX_HTML)

@app.get('/health')
def health():
    return jsonify({'ok': True, 'service': 'openkold', 'time': now_iso()})

# --- Contacts API ---

@app.get('/api/contacts')
def list_contacts():
    c = db()
    rows = c.execute('SELECT * FROM contacts ORDER BY created_at DESC LIMIT 200').fetchall()
    c.close()
    return jsonify({'contacts': [dict(r) for r in rows]})

@app.post('/api/contacts')
def create_contact():
    d = request.json or request.form
    name = d.get('name', '').strip()
    phone = normalize_phone(d.get('phone', ''))
    email = d.get('email', '').strip()
    source = d.get('source', 'manual')
    c = db()
    c.execute('INSERT INTO contacts(name, phone, email, source, created_at) VALUES (?, ?, ?, ?, ?)',
              (name, phone, email, source, now_iso()))
    c.commit()
    cid = c.execute('SELECT last_insert_rowid()').fetchone()[0]
    c.close()
    return jsonify({'id': cid}), 201

# --- Form Webhooks ---

@app.post('/api/forms/<form_key>/submit')
def form_submit(form_key):
    c = db()
    form = c.execute('SELECT * FROM forms WHERE form_key=?', (form_key,)).fetchone()
    if not form:
        # Auto-create form on first use
        c.execute('INSERT INTO forms(form_key, name, created_at) VALUES (?, ?, ?)',
                  (form_key, form_key.replace('-', ' ').title(), now_iso()))
        c.commit()
    d = request.json or request.form
    name = d.get('name', d.get('full_name', '')).strip()
    phone = normalize_phone(d.get('phone', d.get('phone_number', '')))
    email = d.get('email', d.get('email_address', '')).strip()
    message = d.get('message', d.get('body', '')).strip()
    source = f'form:{form_key}'
    c.execute('INSERT INTO contacts(name, phone, email, source, created_at) VALUES (?, ?, ?, ?, ?)',
              (name, phone, email, source, now_iso()))
    contact_id = c.execute('SELECT last_insert_rowid()').fetchone()[0]
    if message:
        conv = get_or_create_conversation(c, contact_id)
        c.execute('UPDATE conversations SET last_message=?, last_direction=?, last_at=?, unread=1 WHERE id=?',
                  (message, 'inbound', now_iso(), conv['id']))
        c.execute('INSERT INTO messages(conversation_id, direction, body, sent_at) VALUES (?, ?, ?, ?)',
                  (conv['id'], 'inbound', message, now_iso()))
    c.commit()
    c.close()
    if request.headers.get('Content-Type', '').startswith('application/json'):
        return jsonify({'ok': True, 'contact_id': contact_id})
    return redirect(d.get('redirect', '/'))

# --- Campaigns ---

@app.get('/api/campaigns')
def list_campaigns():
    c = db()
    rows = c.execute('SELECT * FROM campaigns ORDER BY created_at DESC LIMIT 50').fetchall()
    c.close()
    return jsonify({'campaigns': [dict(r) for r in rows]})

@app.post('/api/campaigns')
def create_campaign():
    d = request.json or {}
    name = d.get('name', '').strip()
    message = d.get('message', '').strip()
    contact_ids = d.get('contact_ids', [])
    if not name or not message:
        return jsonify({'error': 'Name and message required'}), 400
    cid = secrets.token_hex(8)
    c = db()
    c.execute('INSERT INTO campaigns(id, name, message, status, created_at) VALUES (?, ?, ?, ?, ?)',
              (cid, name, message, 'draft', now_iso()))
    for contact_id in contact_ids:
        c.execute('INSERT INTO campaign_contacts(campaign_id, contact_id) VALUES (?, ?)', (cid, contact_id))
    c.commit()
    c.close()
    return jsonify({'id': cid}), 201

@app.post('/api/campaigns/<campaign_id>/send')
def send_campaign(campaign_id):
    sms = get_sms_provider()
    if not sms:
        return jsonify({'error': 'No SMS provider configured'}), 503
    c = db()
    camp = c.execute('SELECT * FROM campaigns WHERE id=?', (campaign_id,)).fetchone()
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
def list_conversations():
    c = db()
    rows = c.execute('''SELECT cv.*, ct.name, ct.phone FROM conversations cv
                        JOIN contacts ct ON ct.id = cv.contact_id
                        ORDER BY cv.last_at DESC LIMIT 100''').fetchall()
    c.close()
    return jsonify({'conversations': [dict(r) for r in rows]})

@app.get('/api/conversations/<int:conv_id>')
def get_conversation(conv_id):
    c = db()
    conv = c.execute('''SELECT cv.*, ct.name, ct.phone FROM conversations cv
                        JOIN contacts ct ON ct.id = cv.contact_id WHERE cv.id=?''', (conv_id,)).fetchone()
    msgs = c.execute('SELECT * FROM messages WHERE conversation_id=? ORDER BY sent_at', (conv_id,)).fetchall()
    c.execute('UPDATE conversations SET unread=0 WHERE id=?', (conv_id,))
    c.commit()
    c.close()
    return jsonify({'conversation': dict(conv), 'messages': [dict(m) for m in msgs]})

@app.post('/api/conversations/<int:conv_id>/reply')
def reply_conversation(conv_id):
    body = (request.json or {}).get('body', '').strip()
    if not body:
        return jsonify({'error': 'Body required'}), 400
    c = db()
    conv = c.execute('''SELECT cv.*, ct.phone FROM conversations cv
                        JOIN contacts ct ON ct.id = cv.contact_id WHERE cv.id=?''', (conv_id,)).fetchone()
    if not conv:
        c.close()
        return jsonify({'error': 'Not found'}), 404
    sms = get_sms_provider()
    if sms and conv['phone']:
        sms.send(conv['phone'], body)
    c.execute('INSERT INTO messages(conversation_id, direction, body, sent_at) VALUES (?, ?, ?, ?)',
              (conv_id, 'outbound', body, now_iso()))
    c.execute('UPDATE conversations SET last_message=?, last_direction=?, last_at=? WHERE id=?',
              (body, 'outbound', now_iso(), conv_id))
    c.commit()
    c.close()
    return jsonify({'ok': True})

# --- Webhook for inbound SMS (Twilio) ---

@app.post('/webhooks/sms/twilio')
def twilio_webhook():
    from_num = request.form.get('From', '')
    body = request.form.get('Body', '')
    phone = normalize_phone(from_num)
    c = db()
    contact = c.execute('SELECT * FROM contacts WHERE phone=?', (phone,)).fetchone()
    if not contact:
        c.execute('INSERT INTO contacts(name, phone, source, created_at) VALUES (?, ?, ?, ?)',
                  ('', phone, 'sms-inbound', now_iso()))
        contact_id = c.execute('SELECT last_insert_rowid()').fetchone()[0]
    else:
        contact_id = contact['id']
    conv = get_or_create_conversation(c, contact_id)
    c.execute('UPDATE conversations SET last_message=?, last_direction=?, last_at=?, unread=1 WHERE id=?',
              (body, 'inbound', now_iso(), conv['id']))
    c.execute('INSERT INTO messages(conversation_id, direction, body, sent_at) VALUES (?, ?, ?, ?)',
              (conv['id'], 'inbound', body, now_iso()))
    c.commit()
    c.close()
    return '<?xml version="1.0" encoding="UTF-8"?><Response></Response>', 200, {'Content-Type': 'text/xml'}

# --- Minimal UI ---

INDEX_HTML = '''<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>OpenKold CRM</title>
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body { font-family: system-ui, -apple-system, sans-serif; background: #0a0c12; color: #e4e7ef; }
    .container { max-width: 1200px; margin: 0 auto; padding: 20px; }
    h1 { color: #8c72f5; margin-bottom: 20px; }
    .card { background: #121622; border: 1px solid #ffffff17; border-radius: 12px; padding: 20px; margin-bottom: 20px; }
    .card h2 { margin-bottom: 15px; font-size: 18px; }
    table { width: 100%; border-collapse: collapse; }
    th, td { padding: 10px; text-align: left; border-bottom: 1px solid #ffffff10; }
    th { color: #8c72f5; font-weight: 600; }
    input, textarea, select { width: 100%; padding: 10px; margin: 5px 0; background: #0b0e17; border: 1px solid #ffffff20; border-radius: 8px; color: #fff; }
    button { padding: 10px 20px; background: #8c72f5; color: white; border: 0; border-radius: 8px; cursor: pointer; font-weight: 600; }
    button:hover { background: #7a62e5; }
    .tabs { display: flex; gap: 10px; margin-bottom: 20px; }
    .tab { padding: 10px 20px; background: #121622; border: 1px solid #ffffff17; border-radius: 8px; cursor: pointer; }
    .tab.active { background: #8c72f5; }
    .form-group { margin-bottom: 15px; }
    label { display: block; margin-bottom: 5px; color: #a5aec0; }
    .webhook-url { background: #0b0e17; padding: 10px; border-radius: 8px; font-family: monospace; word-break: break-all; }
  </style>
</head>
<body>
  <div class="container">
    <h1>OpenKold CRM</h1>
    <div class="tabs">
      <div class="tab active" onclick="showTab('contacts')">Contacts</div>
      <div class="tab" onclick="showTab('campaigns')">Campaigns</div>
      <div class="tab" onclick="showTab('conversations')">Conversations</div>
      <div class="tab" onclick="showTab('forms')">Forms</div>
    </div>
    <div id="contacts" class="tab-content">
      <div class="card">
        <h2>Add Contact</h2>
        <div class="form-group"><label>Name</label><input id="c-name"></div>
        <div class="form-group"><label>Phone</label><input id="c-phone"></div>
        <div class="form-group"><label>Email</label><input id="c-email"></div>
        <button onclick="addContact()">Add</button>
      </div>
      <div class="card">
        <h2>Contacts</h2>
        <table><thead><tr><th>Name</th><th>Phone</th><th>Email</th><th>Source</th></tr></thead><tbody id="contacts-list"></tbody></table>
      </div>
    </div>
    <div id="campaigns" class="tab-content" style="display:none">
      <div class="card">
        <h2>New Campaign</h2>
        <div class="form-group"><label>Name</label><input id="camp-name"></div>
        <div class="form-group"><label>Message</label><textarea id="camp-msg" rows="3"></textarea></div>
        <button onclick="createCampaign()">Create</button>
      </div>
      <div class="card">
        <h2>Campaigns</h2>
        <table><thead><tr><th>Name</th><th>Status</th><th>Sent</th><th>Created</th></tr></thead><tbody id="campaigns-list"></tbody></table>
      </div>
    </div>
    <div id="conversations" class="tab-content" style="display:none">
      <div class="card">
        <h2>Conversations</h2>
        <table><thead><tr><th>Name</th><th>Phone</th><th>Last Message</th><th>Unread</th></tr></thead><tbody id="conversations-list"></tbody></table>
      </div>
    </div>
    <div id="forms" class="tab-content" style="display:none">
      <div class="card">
        <h2>Form Webhook URL</h2>
        <p style="margin-bottom:10px;color:#a5aec0">Point any form to this URL:</p>
        <div class="webhook-url" id="webhook-url"></div>
        <p style="margin-top:15px;color:#a5aec0">Fields: name, phone, email, message</p>
      </div>
    </div>
  </div>
  <script>
    const base = location.origin;
    document.getElementById('webhook-url').textContent = base + '/api/forms/YOUR_FORM_KEY/submit';
    function showTab(id) {
      document.querySelectorAll('.tab-content').forEach(el => el.style.display = 'none');
      document.querySelectorAll('.tab').forEach(el => el.classList.remove('active'));
      document.getElementById(id).style.display = 'block';
      event.target.classList.add('active');
    }
    async function api(path, opts = {}) {
      const r = await fetch(base + '/api' + path, {headers: {'Content-Type': 'application/json'}, ...opts});
      return r.json();
    }
    async function loadContacts() {
      const d = await api('/contacts');
      document.getElementById('contacts-list').innerHTML = d.contacts.map(c => `<tr><td>${c.name}</td><td>${c.phone}</td><td>${c.email}</td><td>${c.source}</td></tr>`).join('');
    }
    async function loadCampaigns() {
      const d = await api('/campaigns');
      document.getElementById('campaigns-list').innerHTML = d.campaigns.map(c => `<tr><td>${c.name}</td><td>${c.status}</td><td>${c.sent_count}</td><td>${c.created_at.slice(0,10)}</td></tr>`).join('');
    }
    async function loadConversations() {
      const d = await api('/conversations');
      document.getElementById('conversations-list').innerHTML = d.conversations.map(c => `<tr><td>${c.name}</td><td>${c.phone}</td><td>${c.last_message}</td><td>${c.unread ? '?' : ''}</td></tr>`).join('');
    }
    async function addContact() {
      await api('/contacts', {method: 'POST', body: JSON.stringify({name: document.getElementById('c-name').value, phone: document.getElementById('c-phone').value, email: document.getElementById('c-email').value})});
      loadContacts();
    }
    async function createCampaign() {
      await api('/campaigns', {method: 'POST', body: JSON.stringify({name: document.getElementById('camp-name').value, message: document.getElementById('camp-msg').value})});
      loadCampaigns();
    }
    loadContacts(); loadCampaigns(); loadConversations();
  </script>
</body>
</html>'''

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=False)
