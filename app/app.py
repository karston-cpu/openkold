import os
import re
import sqlite3
import secrets
import requests
import smtplib
from email.mime.text import MIMEText
from datetime import datetime, timezone, timedelta
from functools import wraps
from flask import Flask, request, jsonify, render_template_string, redirect, g, session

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
    CREATE TABLE IF NOT EXISTS users (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      account_id INTEGER NOT NULL,
      email TEXT UNIQUE NOT NULL,
      name TEXT DEFAULT '',
      is_admin INTEGER DEFAULT 0,
      active INTEGER DEFAULT 1,
      created_at TEXT NOT NULL,
      FOREIGN KEY(account_id) REFERENCES accounts(id)
    );
    CREATE TABLE IF NOT EXISTS login_codes (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      email TEXT NOT NULL,
      code TEXT NOT NULL,
      expires_at TEXT NOT NULL,
      used INTEGER DEFAULT 0,
      created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_users_email ON users(email);
    CREATE INDEX IF NOT EXISTS idx_login_codes ON login_codes(email, code, used);
    ''')
    c.commit()
    c.close()

init_db()

# --- Auth ---

def get_account():
    key = request.headers.get('X-API-Key') or request.args.get('api_key') or session.get('api_key') or ''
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
            if request.path.startswith('/api/'):
                return jsonify({'error': 'Invalid or missing API key'}), 401
            return redirect('/setup')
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

def needs_setup():
    c = db()
    count = c.execute('SELECT COUNT(*) FROM accounts WHERE active=1').fetchone()[0]
    c.close()
    return count == 0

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

# --- Email ---

def send_email(to, subject, body):
    """Send email via SMTP."""
    host = os.environ.get('SMTP_HOST', '')
    port = int(os.environ.get('SMTP_PORT', 587))
    user = os.environ.get('SMTP_USER', '')
    password = os.environ.get('SMTP_PASS', '')
    from_addr = os.environ.get('SMTP_FROM', user)
    if not all([host, user, password]):
        print(f'[EMAIL] Would send to {to}: {subject}')
        print(f'[EMAIL] Body: {body}')
        return True  # Dev mode: just log
    msg = MIMEText(body)
    msg['Subject'] = subject
    msg['From'] = from_addr
    msg['To'] = to
    with smtplib.SMTP(host, port) as s:
        s.starttls()
        s.login(user, password)
        s.send_message(msg)
    return True

def generate_code():
    return ''.join([str(secrets.randbelow(10)) for _ in range(6)])

# --- Email Auth ---

@app.post('/api/auth/register')
def auth_register():
    d = request.json or {}
    email = d.get('email', '').strip().lower()
    name = d.get('name', '').strip()
    if not email or '@' not in email:
        return jsonify({'error': 'Valid email required'}), 400
    c = db()
    # Check if user exists
    user = c.execute('SELECT * FROM users WHERE email=?', (email,)).fetchone()
    if user:
        c.close()
        return jsonify({'error': 'Email already registered. Try logging in.'}), 409
    # Create account for this user
    api_key = 'ok_' + secrets.token_urlsafe(24)
    c.execute('INSERT INTO accounts(name, api_key, created_at) VALUES (?, ?, ?)',
              (name or email.split('@')[0], api_key, now_iso()))
    account_id = c.execute('SELECT last_insert_rowid()').fetchone()[0]
    # Create user
    c.execute('INSERT INTO users(account_id, email, name, is_admin, created_at) VALUES (?, ?, ?, 1, ?)',
              (account_id, email, name, now_iso()))
    c.commit()
    # Send login code
    code = generate_code()
    expires = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    c.execute('INSERT INTO login_codes(email, code, expires_at, created_at) VALUES (?, ?, ?, ?)',
              (email, code, expires, now_iso()))
    c.commit()
    c.close()
    send_email(email, 'Your KoldEmail CRM login code', f'Your code is: {code}\n\nExpires in 10 minutes.')
    return jsonify({'ok': True, 'message': 'Check your email for a login code'}), 201

@app.post('/api/auth/login')
def auth_login():
    d = request.json or {}
    email = d.get('email', '').strip().lower()
    if not email or '@' not in email:
        return jsonify({'error': 'Valid email required'}), 400
    c = db()
    user = c.execute('SELECT * FROM users WHERE email=? AND active=1', (email,)).fetchone()
    if not user:
        c.close()
        return jsonify({'error': 'Email not found. Register first.'}), 404
    code = generate_code()
    expires = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    c.execute('INSERT INTO login_codes(email, code, expires_at, created_at) VALUES (?, ?, ?, ?)',
              (email, code, expires, now_iso()))
    c.commit()
    c.close()
    send_email(email, 'Your KoldEmail CRM login code', f'Your code is: {code}\n\nExpires in 10 minutes.')
    return jsonify({'ok': True, 'message': 'Check your email for a login code'})

@app.post('/api/auth/verify')
def auth_verify():
    d = request.json or {}
    email = d.get('email', '').strip().lower()
    code = d.get('code', '').strip()
    if not email or not code:
        return jsonify({'error': 'Email and code required'}), 400
    c = db()
    # Find valid code
    row = c.execute('''SELECT * FROM login_codes WHERE email=? AND code=? AND used=0 AND expires_at > ?
                       ORDER BY created_at DESC LIMIT 1''', (email, code, now_iso())).fetchone()
    if not row:
        c.close()
        return jsonify({'error': 'Invalid or expired code'}), 401
    # Mark code as used
    c.execute('UPDATE login_codes SET used=1 WHERE id=?', (row['id'],))
    # Get user and account
    user = c.execute('SELECT u.*, a.api_key FROM users u JOIN accounts a ON a.id=u.account_id WHERE u.email=? AND u.active=1', (email,)).fetchone()
    c.commit()
    c.close()
    if not user:
        return jsonify({'error': 'User not found'}), 404
    session['api_key'] = user['api_key']
    session['user_email'] = email
    return jsonify({'ok': True, 'api_key': user['api_key'], 'email': email})

# --- Login Page ---

LOGIN_HTML = '''<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>KoldEmail CRM — Login</title>
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body { font-family: system-ui, -apple-system, sans-serif; background: #0a0c12; color: #e4e7ef; min-height: 100vh; display: flex; align-items: center; justify-content: center; }
    .login { max-width: 400px; width: 100%; padding: 20px; }
    .logo { text-align: center; margin-bottom: 30px; }
    .logo h1 { color: #8c72f5; font-size: 32px; }
    .logo p { color: #a5aec0; margin-top: 5px; }
    .card { background: #121622; border: 1px solid #ffffff17; border-radius: 16px; padding: 30px; }
    .card h2 { color: #8c72f5; margin-bottom: 20px; font-size: 20px; }
    .form-group { margin-bottom: 16px; }
    label { display: block; margin-bottom: 6px; color: #a5aec0; font-size: 14px; }
    input { width: 100%; padding: 12px; background: #0b0e17; border: 1px solid #ffffff20; border-radius: 8px; color: #fff; font-size: 15px; }
    input:focus { outline: none; border-color: #8c72f5; }
    button { width: 100%; padding: 14px; background: #8c72f5; color: white; border: 0; border-radius: 8px; font-size: 16px; font-weight: 600; cursor: pointer; margin-top: 10px; }
    button:hover { background: #7a62e5; }
    .hint { font-size: 13px; color: #a5aec0; margin-top: 15px; text-align: center; }
    .hint a { color: #8c72f5; }
    .error { background: #ef444420; border: 1px solid #ef4444; color: #ef4444; padding: 10px; border-radius: 8px; margin-bottom: 15px; display: none; }
    .success { background: #39ff1420; border: 1px solid #39ff14; color: #39ff14; padding: 10px; border-radius: 8px; margin-bottom: 15px; display: none; }
    .code-input { letter-spacing: 8px; text-align: center; font-size: 24px; font-family: monospace; }
  </style>
</head>
<body>
  <div class="login">
    <div class="logo">
      <h1>KoldEmail CRM</h1>
      <p id="subtitle">Sign in to your account</p>
    </div>
    <div class="card">
      <div class="error" id="error"></div>
      <div class="success" id="success"></div>
      <div id="email-step">
        <h2>Enter your email</h2>
        <div class="form-group">
          <label>Email address</label>
          <input id="email" type="email" placeholder="you@example.com" autofocus>
        </div>
        <button onclick="sendCode()">Send Login Code</button>
        <p class="hint">No password needed. We'll email you a code.</p>
      </div>
      <div id="code-step" style="display:none">
        <h2>Enter the code</h2>
        <div class="form-group">
          <label>6-digit code from your email</label>
          <input id="code" class="code-input" maxlength="6" placeholder="000000" autofocus>
        </div>
        <button onclick="verifyCode()">Verify & Sign In</button>
        <p class="hint"><a href="#" onclick="showEmailStep(); return false">Use a different email</a></p>
      </div>
      <p class="hint" style="margin-top:20px">Don't have an account? <a href="#" onclick="showRegister(); return false">Create one</a></p>
    </div>
  </div>
  <script>
    let currentEmail = '';
    function showError(msg) {
      document.getElementById('error').textContent = msg;
      document.getElementById('error').style.display = 'block';
      document.getElementById('success').style.display = 'none';
    }
    function showSuccess(msg) {
      document.getElementById('success').textContent = msg;
      document.getElementById('success').style.display = 'block';
      document.getElementById('error').style.display = 'none';
    }
    function showEmailStep() {
      document.getElementById('email-step').style.display = 'block';
      document.getElementById('code-step').style.display = 'none';
    }
    function showRegister() {
      document.getElementById('subtitle').textContent = 'Create your account';
      document.querySelector('#email-step h2').textContent = 'Enter your email';
      document.querySelector('#email-step button').textContent = 'Create Account';
      document.querySelector('#email-step button').onclick = register;
      document.querySelector('.hint:last-child').innerHTML = 'Already have an account? <a href="#" onclick="showLogin(); return false">Sign in</a>';
    }
    function showLogin() {
      location.reload();
    }
    async function sendCode() {
      const email = document.getElementById('email').value.trim();
      if (!email) { showError('Enter your email'); return; }
      currentEmail = email;
      const r = await fetch('/api/auth/login', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({email})});
      const d = await r.json();
      if (d.ok) {
        showSuccess('Check your email for a 6-digit code');
        document.getElementById('email-step').style.display = 'none';
        document.getElementById('code-step').style.display = 'block';
      } else {
        showError(d.error || 'Failed to send code');
      }
    }
    async function register() {
      const email = document.getElementById('email').value.trim();
      if (!email) { showError('Enter your email'); return; }
      currentEmail = email;
      const r = await fetch('/api/auth/register', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({email, name: email.split('@')[0]})});
      const d = await r.json();
      if (d.ok) {
        showSuccess('Account created! Check your email for a login code');
        document.getElementById('email-step').style.display = 'none';
        document.getElementById('code-step').style.display = 'block';
      } else {
        showError(d.error || 'Registration failed');
      }
    }
    async function verifyCode() {
      const code = document.getElementById('code').value.trim();
      if (!code) { showError('Enter the code'); return; }
      const r = await fetch('/api/auth/verify', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({email: currentEmail, code})});
      const d = await r.json();
      if (d.ok) {
        sessionStorage.setItem('koldemail_api_key', d.api_key);
        location.href = '/dashboard';
      } else {
        showError(d.error || 'Invalid code');
      }
    }
    document.getElementById('email').addEventListener('keydown', e => { if (e.key === 'Enter') sendCode(); });
    document.getElementById('code').addEventListener('keydown', e => { if (e.key === 'Enter') verifyCode(); });
  </script>
</body>
</html>'''

@app.get('/login')
def login_page():
    return render_template_string(LOGIN_HTML)

# --- Setup Wizard ---

SETUP_HTML = '''<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>KoldEmail CRM — Setup</title>
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body { font-family: system-ui, -apple-system, sans-serif; background: #0a0c12; color: #e4e7ef; min-height: 100vh; display: flex; align-items: center; justify-content: center; }
    .setup { max-width: 480px; width: 100%; padding: 20px; }
    .logo { text-align: center; margin-bottom: 30px; }
    .logo h1 { color: #8c72f5; font-size: 36px; }
    .logo p { color: #a5aec0; margin-top: 5px; }
    .card { background: #121622; border: 1px solid #ffffff17; border-radius: 16px; padding: 30px; }
    .step { display: none; }
    .step.active { display: block; }
    .step h2 { color: #8c72f5; margin-bottom: 20px; font-size: 20px; }
    .form-group { margin-bottom: 16px; }
    label { display: block; margin-bottom: 6px; color: #a5aec0; font-size: 14px; }
    input, textarea, select { width: 100%; padding: 12px; background: #0b0e17; border: 1px solid #ffffff20; border-radius: 8px; color: #fff; font-size: 15px; }
    input:focus, textarea:focus { outline: none; border-color: #8c72f5; }
    button { width: 100%; padding: 14px; background: #8c72f5; color: white; border: 0; border-radius: 8px; font-size: 16px; font-weight: 600; cursor: pointer; margin-top: 10px; }
    button:hover { background: #7a62e5; }
    .btn-secondary { background: transparent; border: 1px solid #8c72f5; color: #8c72f5; margin-top: 8px; }
    .btn-secondary:hover { background: #8c72f510; }
    .hint { font-size: 13px; color: #a5aec0; margin-top: 5px; }
    .hint a { color: #8c72f5; }
    .success { text-align: center; }
    .success h2 { color: #39ff14; }
    .api-key { background: #0b0e17; padding: 15px; border-radius: 8px; font-family: monospace; word-break: break-all; margin: 15px 0; color: #39ff14; }
    .steps { display: flex; justify-content: center; gap: 8px; margin-bottom: 25px; }
    .step-dot { width: 10px; height: 10px; border-radius: 50%; background: #333; }
    .step-dot.active { background: #8c72f5; }
    .step-dot.done { background: #39ff14; }
  </style>
</head>
<body>
  <div class="setup">
    <div class="logo">
      <h1>KoldEmail CRM</h1>
      <p>Let's get you set up</p>
    </div>
    <div class="steps">
      <div class="step-dot active" id="dot-1"></div>
      <div class="step-dot" id="dot-2"></div>
      <div class="step-dot" id="dot-3"></div>
    </div>
    <div class="card">
      <div class="step active" id="step-1">
        <h2>Welcome</h2>
        <p style="color:#a5aec0;margin-bottom:20px">KoldEmail CRM is a self-hosted CRM for SMS campaigns and conversations. This wizard will get you running in under a minute.</p>
        <button onclick="showStep(2)">Get Started</button>
      </div>
      <div class="step" id="step-2">
        <h2>Your Account</h2>
        <div class="form-group">
          <label>Account name</label>
          <input id="setup-name" placeholder="My Business">
        </div>
        <div class="form-group">
          <label>SMS Provider</label>
          <select id="setup-provider">
            <option value="twilio">Twilio</option>
            <option value="sendivo">Sendivo</option>
            <option value="webhook">Generic Webhook</option>
            <option value="none">Skip for now</option>
          </select>
        </div>
        <button onclick="showStep(3)">Next</button>
      </div>
      <div class="step" id="step-3">
        <h2>Twilio Credentials</h2>
        <div id="twilio-fields">
          <div class="form-group">
            <label>Account SID</label>
            <input id="setup-twilio-sid" placeholder="ACxxxxxxxxxxxxxxxxxxxxxxxx">
            <div class="hint">Found in your <a href="https://console.twilio.com" target="_blank">Twilio Console</a></div>
          </div>
          <div class="form-group">
            <label>Auth Token</label>
            <input id="setup-twilio-token" type="password" placeholder="Your auth token">
          </div>
          <div class="form-group">
            <label>Phone Number</label>
            <input id="setup-twilio-phone" placeholder="+15551234567">
            <div class="hint">Your Twilio phone number with country code</div>
          </div>
        </div>
        <div id="sendivo-fields" style="display:none">
          <div class="form-group">
            <label>Sendivo API Key</label>
            <input id="setup-sendivo-key" placeholder="Your Sendivo API key">
          </div>
        </div>
        <div id="webhook-fields" style="display:none">
          <div class="form-group">
            <label>Webhook URL</label>
            <input id="setup-webhook-url" placeholder="https://your-sms-service.com/send">
            <div class="hint">POST {to, body} to this URL</div>
          </div>
        </div>
        <button onclick="finishSetup()">Finish Setup</button>
        <button class="btn-secondary" onclick="showStep(2)">Back</button>
      </div>
      <div class="step success" id="step-done">
        <h2>You're all set!</h2>
        <p style="color:#a5aec0;margin-bottom:15px">Your API key (save this — you'll need it for API access):</p>
        <div class="api-key" id="api-key-display"></div>
        <button onclick="location.reload()">Open Dashboard</button>
      </div>
    </div>
  </div>
  <script>
    let currentStep = 1;
    function showStep(n) {
      document.querySelectorAll('.step').forEach(el => el.classList.remove('active'));
      document.getElementById('step-' + n).classList.add('active');
      document.querySelectorAll('.step-dot').forEach((el, i) => {
        el.classList.remove('active', 'done');
        if (i + 1 < n) el.classList.add('done');
        if (i + 1 === n) el.classList.add('active');
      });
      currentStep = n;
      const provider = document.getElementById('setup-provider').value;
      document.getElementById('twilio-fields').style.display = provider === 'twilio' ? 'block' : 'none';
      document.getElementById('sendivo-fields').style.display = provider === 'sendivo' ? 'block' : 'none';
      document.getElementById('webhook-fields').style.display = provider === 'webhook' ? 'block' : 'none';
    }
    document.getElementById('setup-provider').addEventListener('change', () => {
      const provider = document.getElementById('setup-provider').value;
      document.getElementById('twilio-fields').style.display = provider === 'twilio' ? 'block' : 'none';
      document.getElementById('sendivo-fields').style.display = provider === 'sendivo' ? 'block' : 'none';
      document.getElementById('webhook-fields').style.display = provider === 'webhook' ? 'block' : 'none';
    });
    async function finishSetup() {
      const name = document.getElementById('setup-name').value.trim();
      if (!name) { alert('Enter an account name'); return; }
      const provider = document.getElementById('setup-provider').value;
      const body = { name };
      if (provider === 'twilio') {
        body.twilio_sid = document.getElementById('setup-twilio-sid').value;
        body.twilio_token = document.getElementById('setup-twilio-token').value;
        body.twilio_phone = document.getElementById('setup-twilio-phone').value;
      } else if (provider === 'sendivo') {
        body.sendivo_key = document.getElementById('setup-sendivo-key').value;
      } else if (provider === 'webhook') {
        body.sms_webhook_url = document.getElementById('setup-webhook-url').value;
      }
      const r = await fetch('/api/setup', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(body)
      });
      const d = await r.json();
      if (d.api_key) {
        document.getElementById('api-key-display').textContent = d.api_key;
        document.querySelectorAll('.step').forEach(el => el.classList.remove('active'));
        document.getElementById('step-done').classList.add('active');
        document.querySelectorAll('.step-dot').forEach(el => el.classList.add('done'));
      } else {
        alert(d.error || 'Setup failed');
      }
    }
  </script>
</body>
</html>'''

@app.get('/setup')
def setup_page():
    if not needs_setup():
        return redirect('/dashboard')
    return render_template_string(SETUP_HTML)

@app.post('/api/setup')
def setup_api():
    if not needs_setup():
        return jsonify({'error': 'Already set up'}), 400
    d = request.json or {}
    name = d.get('name', '').strip()
    if not name:
        return jsonify({'error': 'Name required'}), 400
    api_key = 'ok_' + secrets.token_urlsafe(24)
    c = db()
    c.execute('''INSERT INTO accounts(name, api_key, twilio_sid, twilio_token, twilio_phone,
                 sendivo_key, sendivo_base, sms_webhook_url, created_at)
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)''',
              (name, api_key,
               d.get('twilio_sid', ''), d.get('twilio_token', ''), d.get('twilio_phone', ''),
               d.get('sendivo_key', ''), d.get('sendivo_base', ''), d.get('sms_webhook_url', ''),
               now_iso()))
    c.commit()
    c.close()
    session['api_key'] = api_key
    return jsonify({'ok': True, 'api_key': api_key}), 201

# --- Dashboard (requires auth) ---

DASHBOARD_HTML = '''<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>KoldEmail CRM</title>
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body { font-family: system-ui, -apple-system, sans-serif; background: #0a0c12; color: #e4e7ef; }
    .container { max-width: 1100px; margin: 0 auto; padding: 20px; }
    h1 { color: #8c72f5; margin-bottom: 20px; }
    .card { background: #121622; border: 1px solid #ffffff17; border-radius: 12px; padding: 20px; margin-bottom: 20px; }
    .card h2 { margin-bottom: 15px; font-size: 18px; color: #8c72f5; }
    table { width: 100%; border-collapse: collapse; }
    th, td { padding: 10px; text-align: left; border-bottom: 1px solid #ffffff10; }
    th { color: #8c72f5; font-weight: 600; font-size: 13px; }
    td { font-size: 14px; }
    input, textarea, select { width: 100%; padding: 10px; margin: 5px 0; background: #0b0e17; border: 1px solid #ffffff20; border-radius: 8px; color: #fff; }
    button { padding: 10px 20px; background: #8c72f5; color: white; border: 0; border-radius: 8px; cursor: pointer; font-weight: 600; }
    button:hover { background: #7a62e5; }
    .tabs { display: flex; gap: 8px; margin-bottom: 20px; }
    .tab { padding: 10px 20px; background: #121622; border: 1px solid #ffffff17; border-radius: 8px; cursor: pointer; color: #a5aec0; }
    .tab.active { background: #8c72f5; color: white; }
    .form-group { margin-bottom: 15px; }
    label { display: block; margin-bottom: 5px; color: #a5aec0; font-size: 14px; }
    .webhook-url { background: #0b0e17; padding: 12px; border-radius: 8px; font-family: monospace; word-break: break-all; font-size: 13px; color: #39ff14; }
    .msg { padding: 8px 12px; border-radius: 8px; margin: 5px 0; max-width: 70%; }
    .msg.in { background: #1a1a2e; }
    .msg.out { background: #8c72f5; margin-left: auto; }
    .msg-list { max-height: 300px; overflow-y: auto; }
  </style>
</head>
<body>
  <div class="container">
    <h1>KoldEmail CRM</h1>
    <div class="tabs">
      <div class="tab active" onclick="showTab('contacts')">Contacts</div>
      <div class="tab" onclick="showTab('campaigns')">Campaigns</div>
      <div class="tab" onclick="showTab('conversations')">Conversations</div>
      <div class="tab" onclick="showTab('forms')">Forms</div>
      <div class="tab" onclick="showTab('settings')">Settings</div>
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
        <div id="conv-list"></div>
      </div>
    </div>
    <div id="forms" class="tab-content" style="display:none">
      <div class="card">
        <h2>Create Form</h2>
        <div class="form-group"><label>Form name</label><input id="form-name" placeholder="Contact Us"></div>
        <div class="form-group"><label>Auto-reply message (optional)</label><input id="form-reply" placeholder="Thanks! We'll be in touch."></div>
        <button onclick="createForm()">Create Form</button>
      </div>
      <div class="card">
        <h2>Your Forms</h2>
        <div id="forms-list"></div>
      </div>
    </div>
    <div id="settings" class="tab-content" style="display:none">
      <div class="card">
        <h2>Account</h2>
        <div id="account-info"></div>
      </div>
      <div class="card">
        <h2>API Key</h2>
        <div class="webhook-url" id="api-key-display"></div>
        <p style="margin-top:10px;font-size:13px;color:#a5aec0">Use this in the X-API-Key header for API access.</p>
      </div>
    </div>
  </div>
  <script>
    const apiKey = sessionStorage.getItem('koldemail_api_key') || '';
    function showTab(id) {
      document.querySelectorAll('.tab-content').forEach(el => el.style.display = 'none');
      document.querySelectorAll('.tab').forEach(el => el.classList.remove('active'));
      document.getElementById(id).style.display = 'block';
      event.target.classList.add('active');
    }
    async function api(path, opts = {}) {
      const r = await fetch('/api' + path, {headers: {'Content-Type': 'application/json', 'X-API-Key': apiKey}, ...opts});
      return r.json();
    }
    async function loadContacts() {
      const d = await api('/contacts');
      document.getElementById('contacts-list').innerHTML = (d.contacts || []).map(c => `<tr><td>${c.name}</td><td>${c.phone}</td><td>${c.email}</td><td>${c.source}</td></tr>`).join('');
    }
    async function loadCampaigns() {
      const d = await api('/campaigns');
      document.getElementById('campaigns-list').innerHTML = (d.campaigns || []).map(c => `<tr><td>${c.name}</td><td>${c.status}</td><td>${c.sent_count}</td><td>${c.created_at.slice(0,10)}</td></tr>`).join('');
    }
    async function loadConversations() {
      const d = await api('/conversations');
      document.getElementById('conv-list').innerHTML = (d.conversations || []).map(c => `<div style="padding:10px;border-bottom:1px solid #ffffff10"><strong>${c.name || c.phone}</strong><br><span style="color:#a5aec0;font-size:13px">${c.last_message}</span></div>`).join('');
    }
    async function loadForms() {
      const d = await api('/forms');
      document.getElementById('forms-list').innerHTML = (d.forms || []).map(f => `<div style="padding:10px;border-bottom:1px solid #ffffff10"><strong>${f.name}</strong><br><div class="webhook-url" style="margin-top:5px">${f.url}</div></div>`).join('');
    }
    async function loadAccount() {
      const d = await api('/me');
      document.getElementById('account-info').innerHTML = `<strong>${d.name}</strong><br><span style="color:#a5aec0">${d.twilio_phone || 'No phone configured'}</span>`;
      document.getElementById('api-key-display').textContent = apiKey;
    }
    async function addContact() {
      await api('/contacts', {method: 'POST', body: JSON.stringify({name: document.getElementById('c-name').value, phone: document.getElementById('c-phone').value, email: document.getElementById('c-email').value})});
      loadContacts();
    }
    async function createCampaign() {
      await api('/campaigns', {method: 'POST', body: JSON.stringify({name: document.getElementById('camp-name').value, message: document.getElementById('camp-msg').value})});
      loadCampaigns();
    }
    async function createForm() {
      await api('/forms', {method: 'POST', body: JSON.stringify({name: document.getElementById('form-name').value, auto_reply: document.getElementById('form-reply').value})});
      loadForms();
    }
    // Get API key from session
    if (!apiKey) {
      // Try to get it from the server session
      fetch('/api/me').then(r => {
        if (r.status === 401) location.href = '/setup';
      });
    } else {
      loadContacts(); loadCampaigns(); loadConversations(); loadForms(); loadAccount();
    }
  </script>
</body>
</html>'''

@app.get('/dashboard')
@require_auth
def dashboard():
    return render_template_string(DASHBOARD_HTML)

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

# --- Root ---

@app.get('/')
def index():
    if needs_setup():
        return redirect('/setup')
    if not get_account():
        return redirect('/login')
    return redirect('/dashboard')

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=False)
