import os
import re
import json
import sqlite3
import secrets
import smtplib
import requests
import threading
import time
from email.mime.text import MIMEText
from datetime import datetime, timezone, timedelta
from functools import wraps
from flask import Flask, request, jsonify, render_template_string, redirect, g, session

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', secrets.token_hex(32))

DB_PATH = os.environ.get('DATABASE_URL', 'sqlite:///data/koldemail.db').replace('sqlite:///', '')
os.makedirs(os.path.dirname(DB_PATH) if os.path.dirname(DB_PATH) else 'data', exist_ok=True)

def db():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON')
    c.execute('PRAGMA journal_mode=WAL')
    return c

def init_db():
    c = db()
    c.executescript('''
    CREATE TABLE IF NOT EXISTS accounts (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, api_key TEXT UNIQUE NOT NULL, parent_account_id INTEGER DEFAULT NULL, twilio_sid TEXT DEFAULT '', twilio_token TEXT DEFAULT '', twilio_phone TEXT DEFAULT '', sendivo_key TEXT DEFAULT '', sendivo_base TEXT DEFAULT '', sms_webhook_url TEXT DEFAULT '', auto_reply TEXT DEFAULT '', auto_reply_enabled INTEGER DEFAULT 0, ai_provider TEXT DEFAULT '', ai_key TEXT DEFAULT '', ai_model TEXT DEFAULT '', ai_prompt TEXT DEFAULT '', ai_enabled INTEGER DEFAULT 0, active INTEGER DEFAULT 1, created_at TEXT NOT NULL, FOREIGN KEY(parent_account_id) REFERENCES accounts(id));
    CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL, email TEXT UNIQUE NOT NULL, name TEXT DEFAULT '', is_admin INTEGER DEFAULT 0, active INTEGER DEFAULT 1, created_at TEXT NOT NULL, FOREIGN KEY(account_id) REFERENCES accounts(id));
    CREATE TABLE IF NOT EXISTS login_codes (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL, code TEXT NOT NULL, expires_at TEXT NOT NULL, used INTEGER DEFAULT 0, created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS contacts (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL, name TEXT DEFAULT '', phone TEXT DEFAULT '', email TEXT DEFAULT '', source TEXT DEFAULT '', tags TEXT DEFAULT '', notes TEXT DEFAULT '', custom_fields TEXT DEFAULT '{}', dnd INTEGER DEFAULT 0, created_at TEXT NOT NULL, FOREIGN KEY(account_id) REFERENCES accounts(id));
    CREATE TABLE IF NOT EXISTS campaigns (id TEXT PRIMARY KEY, account_id INTEGER NOT NULL, name TEXT NOT NULL, message TEXT NOT NULL, status TEXT DEFAULT 'draft', sent_count INTEGER DEFAULT 0, drip_size INTEGER DEFAULT 0, drip_interval INTEGER DEFAULT 0, created_at TEXT NOT NULL, FOREIGN KEY(account_id) REFERENCES accounts(id));
    CREATE TABLE IF NOT EXISTS campaign_contacts (id INTEGER PRIMARY KEY AUTOINCREMENT, campaign_id TEXT NOT NULL, contact_id INTEGER NOT NULL, status TEXT DEFAULT 'pending', sent_at TEXT, FOREIGN KEY(campaign_id) REFERENCES campaigns(id), FOREIGN KEY(contact_id) REFERENCES contacts(id));
    CREATE TABLE IF NOT EXISTS conversations (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL, contact_id INTEGER NOT NULL, last_message TEXT DEFAULT '', last_direction TEXT DEFAULT '', last_at TEXT, unread INTEGER DEFAULT 0, FOREIGN KEY(account_id) REFERENCES accounts(id), FOREIGN KEY(contact_id) REFERENCES contacts(id));
    CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id INTEGER NOT NULL, direction TEXT NOT NULL, body TEXT NOT NULL, sent_at TEXT NOT NULL, FOREIGN KEY(conversation_id) REFERENCES conversations(id));
    CREATE TABLE IF NOT EXISTS forms (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL, form_key TEXT UNIQUE NOT NULL, name TEXT NOT NULL, auto_reply TEXT DEFAULT '', auto_reply_enabled INTEGER DEFAULT 0, created_at TEXT NOT NULL, FOREIGN KEY(account_id) REFERENCES accounts(id));
    CREATE TABLE IF NOT EXISTS tags (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL, name TEXT NOT NULL, color TEXT DEFAULT '#8c72f5', created_at TEXT NOT NULL, FOREIGN KEY(account_id) REFERENCES accounts(id));
    CREATE TABLE IF NOT EXISTS contact_tags (contact_id INTEGER NOT NULL, tag_id INTEGER NOT NULL, PRIMARY KEY(contact_id, tag_id), FOREIGN KEY(contact_id) REFERENCES contacts(id), FOREIGN KEY(tag_id) REFERENCES tags(id));
    CREATE TABLE IF NOT EXISTS workflows (id TEXT PRIMARY KEY, account_id INTEGER NOT NULL, name TEXT NOT NULL, trigger_type TEXT NOT NULL, trigger_config TEXT DEFAULT '{}', steps TEXT DEFAULT '[]', status TEXT DEFAULT 'draft', created_at TEXT NOT NULL, FOREIGN KEY(account_id) REFERENCES accounts(id));
    CREATE TABLE IF NOT EXISTS workflow_enrollments (id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_id TEXT NOT NULL, contact_id INTEGER NOT NULL, current_step INTEGER DEFAULT 0, status TEXT DEFAULT 'active', enrolled_at TEXT NOT NULL, completed_at TEXT, FOREIGN KEY(workflow_id) REFERENCES workflows(id), FOREIGN KEY(contact_id) REFERENCES contacts(id));
    CREATE TABLE IF NOT EXISTS workflow_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, enrollment_id INTEGER NOT NULL, step_index INTEGER NOT NULL, action_type TEXT NOT NULL, status TEXT NOT NULL, detail TEXT DEFAULT '', executed_at TEXT NOT NULL, FOREIGN KEY(enrollment_id) REFERENCES workflow_enrollments(id));
    CREATE INDEX IF NOT EXISTS idx_contacts_account ON contacts(account_id);
    CREATE INDEX IF NOT EXISTS idx_contacts_phone ON contacts(phone);
    CREATE INDEX IF NOT EXISTS idx_contacts_tags ON contacts(tags);
    CREATE INDEX IF NOT EXISTS idx_conversations_account ON conversations(account_id);
    CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, sent_at);
    CREATE INDEX IF NOT EXISTS idx_forms_key ON forms(form_key);
    CREATE INDEX IF NOT EXISTS idx_accounts_key ON accounts(api_key);
    CREATE INDEX IF NOT EXISTS idx_users_email ON users(email);
    CREATE INDEX IF NOT EXISTS idx_login_codes ON login_codes(email, code, used);
    CREATE INDEX IF NOT EXISTS idx_tags_account ON tags(account_id);
    CREATE INDEX IF NOT EXISTS idx_workflows_account ON workflows(account_id);
    CREATE INDEX IF NOT EXISTS idx_enrollments_workflow ON workflow_enrollments(workflow_id, status);
    CREATE TABLE IF NOT EXISTS smart_lists (id TEXT PRIMARY KEY, account_id INTEGER NOT NULL, name TEXT NOT NULL, filters TEXT DEFAULT '{}', contact_count INTEGER DEFAULT 0, created_at TEXT NOT NULL, FOREIGN KEY(account_id) REFERENCES accounts(id));
    CREATE TABLE IF NOT EXISTS templates (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL, name TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL, FOREIGN KEY(account_id) REFERENCES accounts(id));
    CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY AUTOINCREMENT, contact_id INTEGER NOT NULL, account_id INTEGER NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL, FOREIGN KEY(contact_id) REFERENCES contacts(id), FOREIGN KEY(account_id) REFERENCES accounts(id));
    CREATE TABLE IF NOT EXISTS tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, contact_id INTEGER NOT NULL, account_id INTEGER NOT NULL, title TEXT NOT NULL, due_at TEXT DEFAULT '', done INTEGER DEFAULT 0, created_at TEXT NOT NULL, FOREIGN KEY(contact_id) REFERENCES contacts(id), FOREIGN KEY(account_id) REFERENCES accounts(id));
    CREATE TABLE IF NOT EXISTS activity_log (id INTEGER PRIMARY KEY AUTOINCREMENT, contact_id INTEGER NOT NULL, account_id INTEGER NOT NULL, type TEXT NOT NULL, detail TEXT DEFAULT '', created_at TEXT NOT NULL, FOREIGN KEY(contact_id) REFERENCES contacts(id), FOREIGN KEY(account_id) REFERENCES accounts(id));
    CREATE TABLE IF NOT EXISTS blocked_numbers (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL, phone TEXT NOT NULL, reason TEXT DEFAULT 'STOP', created_at TEXT NOT NULL, FOREIGN KEY(account_id) REFERENCES accounts(id));
    CREATE INDEX IF NOT EXISTS idx_smart_lists ON smart_lists(account_id);
    CREATE INDEX IF NOT EXISTS idx_templates ON templates(account_id);
    CREATE INDEX IF NOT EXISTS idx_notes ON notes(contact_id);
    CREATE INDEX IF NOT EXISTS idx_tasks ON tasks(contact_id, done);
    CREATE INDEX IF NOT EXISTS idx_activity ON activity_log(contact_id, created_at);
    CREATE INDEX IF NOT EXISTS idx_blocked ON blocked_numbers(account_id, phone);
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
            return redirect('/login')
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
        self.sid = sid; self.token = token; self.from_phone = from_phone
    def send(self, to, body):
        if not all([self.sid, self.token, self.from_phone]): raise RuntimeError('Twilio not configured')
        r = requests.post(f'https://api.twilio.com/2010-04-01/Accounts/{self.sid}/Messages.json', auth=(self.sid, self.token), data={'To': to, 'From': self.from_phone, 'Body': body}, timeout=30)
        return r.ok

class SendivoSMS(SMSProvider):
    def __init__(self, key, base_url):
        self.key = key; self.base_url = base_url or 'https://app.sendivo.io/api/v1'
    def send(self, to, body):
        if not self.key: raise RuntimeError('Sendivo not configured')
        r = requests.post(f'{self.base_url}/sms', headers={'Authorization': f'Bearer {self.key}', 'Content-Type': 'application/json'}, json={'to': to, 'message': body}, timeout=30)
        return r.ok

class WebhookSMS(SMSProvider):
    def __init__(self, url):
        self.url = url
    def send(self, to, body):
        if not self.url: raise RuntimeError('SMS webhook not configured')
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

# --- Email ---

def send_email(to, subject, body):
    host = os.environ.get('SMTP_HOST', '')
    port = int(os.environ.get('SMTP_PORT', 25))
    user = os.environ.get('SMTP_USER', '')
    password = os.environ.get('SMTP_PASS', '')
    from_addr = os.environ.get('SMTP_FROM', user or 'noreply@koldemail.com')
    if not host:
        print(f'[EMAIL] Would send to {to}: {subject}')
        print(f'[EMAIL] Body: {body}')
        return True
    msg = MIMEText(body)
    msg['Subject'] = subject; msg['From'] = from_addr; msg['To'] = to
    with smtplib.SMTP(host, port) as s:
        if user and password:
            s.starttls(); s.login(user, password)
        s.send_message(msg)
    return True

def generate_code():
    return ''.join([str(secrets.randbelow(10)) for _ in range(6)])

# --- AI ---

def ai_generate_reply(account, conversation_history, contact_name=''):
    """Generate an AI reply using the account's AI settings."""
    if not account['ai_enabled'] or not account['ai_key']:
        return None
    provider = account['ai_provider'] or 'openai'
    api_key = account['ai_key']
    model = account['ai_model'] or 'gpt-4o-mini'
    system_prompt = account['ai_prompt'] or 'You are a helpful assistant for a local business. Be friendly, professional, and concise. Answer questions and try to help the customer.'
    messages = [{'role': 'system', 'content': system_prompt}]
    for msg in conversation_history:
        role = 'user' if msg['direction'] == 'inbound' else 'assistant'
        messages.append({'role': role, 'content': msg['body']})
    try:
        if provider == 'anthropic':
            r = requests.post('https://api.anthropic.com/v1/messages', headers={'x-api-key': api_key, 'anthropic-version': '2023-06-01', 'Content-Type': 'application/json'}, json={'model': model, 'max_tokens': 300, 'system': system_prompt, 'messages': [{'role': m['role'], 'content': m['content']} for m in messages if m['role'] != 'system']}, timeout=30)
            if r.ok:
                return r.json()['content'][0]['text']
        else:
            r = requests.post('https://api.openai.com/v1/chat/completions', headers={'Authorization': f'Bearer {api_key}', 'Content-Type': 'application/json'}, json={'model': model, 'messages': messages, 'max_tokens': 300}, timeout=30)
            if r.ok:
                return r.json()['choices'][0]['message']['content']
    except Exception as e:
        print(f'[AI] Error: {e}')
    return None

# --- Workflow Engine ---

def run_workflow_step(enrollment_id, step, contact, account):
    """Execute a single workflow step."""
    c = db()
    action = step.get('action', '')
    config = step.get('config', {})
    status = 'done'
    detail = ''
    try:
        if action == 'send_sms':
            sms = get_sms_provider(account)
            if sms and contact['phone']:
                message = config.get('message', '')
                message = message.replace('{name}', contact['name'] or 'there').replace('{first_name}', (contact['name'] or 'there').split()[0])
                sms.send(contact['phone'], message)
                detail = f'SMS sent to {contact["phone"]}'
            else:
                status = 'skipped'; detail = 'No SMS provider or phone'
        elif action == 'wait':
            detail = f'Waited {config.get("minutes", 0)} minutes'
        elif action == 'add_tag':
            tag_name = config.get('tag', '')
            if tag_name:
                tag = c.execute('SELECT * FROM tags WHERE account_id=? AND name=?', (account['id'], tag_name)).fetchone()
                if not tag:
                    c.execute('INSERT INTO tags(account_id, name, created_at) VALUES (?, ?, ?)', (account['id'], tag_name, now_iso()))
                    tag = c.execute('SELECT * FROM tags WHERE account_id=? AND name=?', (account['id'], tag_name)).fetchone()
                c.execute('INSERT OR IGNORE INTO contact_tags(contact_id, tag_id) VALUES (?, ?)', (contact['id'], tag['id']))
                detail = f'Tagged: {tag_name}'
        elif action == 'remove_tag':
            tag_name = config.get('tag', '')
            tag = c.execute('SELECT * FROM tags WHERE account_id=? AND name=?', (account['id'], tag_name)).fetchone()
            if tag:
                c.execute('DELETE FROM contact_tags WHERE contact_id=? AND tag_id=?', (contact['id'], tag['id']))
                detail = f'Removed tag: {tag_name}'
        elif action == 'update_field':
            field = config.get('field', '')
            value = config.get('value', '')
            if field and hasattr(contact, field):
                c.execute(f'UPDATE contacts SET {field}=? WHERE id=?', (value, contact['id']))
                detail = f'Updated {field}'
        elif action == 'ai_reply':
            msgs = c.execute('SELECT * FROM messages WHERE conversation_id=(SELECT id FROM conversations WHERE contact_id=? AND account_id=?) ORDER BY sent_at DESC LIMIT 10', (contact['id'], account['id'])).fetchall()
            reply = ai_generate_reply(account, list(reversed(msgs)), contact['name'])
            if reply:
                sms = get_sms_provider(account)
                if sms and contact['phone']:
                    sms.send(contact['phone'], reply)
                    detail = f'AI replied: {reply[:50]}...'
                else:
                    status = 'skipped'; detail = 'No SMS provider'
            else:
                status = 'skipped'; detail = 'AI not configured or error'
        elif action == 'condition':
            field = config.get('field', '')
            operator = config.get('operator', 'equals')
            value = config.get('value', '')
            contact_val = str(contact.get(field, '') if hasattr(contact, 'get') else getattr(contact, field, ''))
            result = False
            if operator == 'equals': result = contact_val == value
            elif operator == 'not_equals': result = contact_val != value
            elif operator == 'contains': result = value.lower() in contact_val.lower()
            elif operator == 'not_contains': result = value.lower() not in contact_val.lower()
            elif operator == 'is_empty': result = not contact_val
            elif operator == 'is_not_empty': result = bool(contact_val)
            detail = f'Condition {field} {operator} {value}: {"true" if result else "false"}'
            if not result:
                status = 'skipped'
                detail += ' — skipping remaining steps'
                # Mark enrollment as completed if condition is false
                c.execute('UPDATE workflow_enrollments SET status=?, completed_at=? WHERE id=?', ('completed', now_iso(), enrollment_id))
                c.commit()
        elif action == 'webhook':
            url = config.get('url', '')
            if url:
                requests.post(url, json={'contact_id': contact['id'], 'phone': contact['phone'], 'name': contact['name'], 'email': contact['email']}, timeout=10)
                detail = f'Webhook: {url}'
        elif action == 'send_email':
            subject = config.get('subject', '')
            body = config.get('body', '')
            if contact['email']:
                send_email(contact['email'], subject, body)
                detail = f'Email sent to {contact["email"]}'
            else:
                status = 'skipped'; detail = 'No email'
    except Exception as e:
        status = 'error'; detail = str(e)
    c.execute('INSERT INTO workflow_logs(enrollment_id, step_index, action_type, status, detail, executed_at) VALUES (?, ?, ?, ?, ?, ?)',
              (enrollment_id, step.get('step_index', 0), action, status, detail, now_iso()))
    c.commit()
    c.close()
    return status

def process_workflow_enrollment(enrollment_id):
    """Process the next step in a workflow enrollment."""
    c = db()
    enr = c.execute('SELECT * FROM workflow_enrollments WHERE id=? AND status=?', (enrollment_id, 'active')).fetchone()
    if not enr:
        c.close(); return
    wf = c.execute('SELECT * FROM workflows WHERE id=?', (enr['workflow_id'],)).fetchone()
    contact = c.execute('SELECT * FROM contacts WHERE id=?', (enr['contact_id'],)).fetchone()
    account = c.execute('SELECT * FROM accounts WHERE id=?', (wf['account_id'],)).fetchone()
    steps = json.loads(wf['steps'])
    step_index = enr['current_step']
    if step_index >= len(steps):
        c.execute('UPDATE workflow_enrollments SET status=?, completed_at=? WHERE id=?', ('completed', now_iso(), enrollment_id))
        c.commit(); c.close(); return
    step = steps[step_index]
    step['step_index'] = step_index
    # Handle wait steps
    if step.get('action') == 'wait':
        minutes = int(step.get('config', {}).get('minutes', 0))
        enrolled = datetime.fromisoformat(enr['enrolled_at'])
        elapsed = (datetime.now(timezone.utc) - enrolled).total_seconds() / 60
        if elapsed < minutes:
            c.close(); return  # Not time yet
    result = run_workflow_step(enrollment_id, step, contact, account)
    c.execute('UPDATE workflow_enrollments SET current_step=? WHERE id=?', (step_index + 1, enrollment_id))
    c.commit(); c.close()

def trigger_workflows(trigger_type, contact_id, account_id, trigger_data=None):
    """Trigger all published workflows matching the trigger type."""
    c = db()
    wfs = c.execute("SELECT * FROM workflows WHERE account_id=? AND trigger_type=? AND status='published'", (account_id, trigger_type)).fetchall()
    for wf in wfs:
        config = json.loads(wf['trigger_config'])
        # Check trigger filters
        if trigger_type == 'form_submitted' and config.get('form_key'):
            if trigger_data and trigger_data.get('form_key') != config['form_key']:
                continue
        if trigger_type == 'tag_added' and config.get('tag'):
            if trigger_data and trigger_data.get('tag') != config['tag']:
                continue
        # Check if already enrolled (prevent duplicates unless allowed)
        existing = c.execute("SELECT * FROM workflow_enrollments WHERE workflow_id=? AND contact_id=? AND status='active'", (wf['id'], contact_id)).fetchone()
        if existing:
            continue
        c.execute('INSERT INTO workflow_enrollments(workflow_id, contact_id, enrolled_at) VALUES (?, ?, ?)', (wf['id'], contact_id, now_iso()))
    c.commit()
    c.close()

def workflow_worker():
    """Background thread that processes workflow enrollments."""
    while True:
        try:
            c = db()
            enrs = c.execute("SELECT id FROM workflow_enrollments WHERE status='active'").fetchall()
            c.close()
            for enr in enrs:
                try:
                    process_workflow_enrollment(enr['id'])
                except Exception as e:
                    print(f'[WORKFLOW] Error processing enrollment {enr["id"]}: {e}')
        except Exception as e:
            print(f'[WORKFLOW] Worker error: {e}')
        time.sleep(30)

# Start workflow worker
threading.Thread(target=workflow_worker, daemon=True).start()

# --- Helpers ---

def now_iso():
    return datetime.now(timezone.utc).isoformat()

def normalize_phone(p):
    d = re.sub(r'\D', '', p or '')
    if len(d) == 10: d = '1' + d
    return '+' + d if len(d) == 11 and d.startswith('1') else ''

def get_or_create_conversation(c, account_id, contact_id):
    row = c.execute('SELECT * FROM conversations WHERE account_id=? AND contact_id=?', (account_id, contact_id)).fetchone()
    if row: return row
    c.execute('INSERT INTO conversations(account_id, contact_id, last_at) VALUES (?, ?, ?)', (account_id, contact_id, now_iso()))
    return c.execute('SELECT * FROM conversations WHERE id=last_insert_rowid()').fetchone()

# --- Setup Wizard ---

SETUP_HTML = '''<!DOCTYPE html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>KoldEmail CRM — Setup</title>
<style>*{box-sizing:border-box;margin:0;padding:0}body{font-family:system-ui,-apple-system,sans-serif;background:#0a0c12;color:#e4e7ef;min-height:100vh;display:flex;align-items:center;justify-content:center}.setup{max-width:480px;width:100%;padding:20px}.logo{text-align:center;margin-bottom:30px}.logo h1{color:#8c72f5;font-size:36px}.logo p{color:#a5aec0;margin-top:5px}.card{background:#121622;border:1px solid #ffffff17;border-radius:16px;padding:30px}.step{display:none}.step.active{display:block}.step h2{color:#8c72f5;margin-bottom:20px;font-size:20px}.form-group{margin-bottom:16px}label{display:block;margin-bottom:6px;color:#a5aec0;font-size:14px}input,textarea,select{width:100%;padding:12px;background:#0b0e17;border:1px solid #ffffff20;border-radius:8px;color:#fff;font-size:15px}input:focus,textarea:focus{outline:none;border-color:#8c72f5}button{width:100%;padding:14px;background:#8c72f5;color:white;border:0;border-radius:8px;font-size:16px;font-weight:600;cursor:pointer;margin-top:10px}button:hover{background:#7a62e5}.btn-secondary{background:transparent;border:1px solid #8c72f5;color:#8c72f5;margin-top:8px}.hint{font-size:13px;color:#a5aec0;margin-top:5px}.hint a{color:#8c72f5}.success{text-align:center}.success h2{color:#39ff14}.api-key{background:#0b0e17;padding:15px;border-radius:8px;font-family:monospace;word-break:break-all;margin:15px 0;color:#39ff14}.steps{display:flex;justify-content:center;gap:8px;margin-bottom:25px}.step-dot{width:10px;height:10px;border-radius:50%;background:#333}.step-dot.active{background:#8c72f5}.step-dot.done{background:#39ff14}</style></head><body>
<div class="setup"><div class="logo"><h1>KoldEmail CRM</h1><p>Let's get you set up</p></div><div class="steps"><div class="step-dot active" id="dot-1"></div><div class="step-dot" id="dot-2"></div><div class="step-dot" id="dot-3"></div></div><div class="card">
<div class="step active" id="step-1"><h2>Welcome</h2><p style="color:#a5aec0;margin-bottom:20px">Self-hosted CRM for SMS campaigns, conversations, and automation. This takes about a minute.</p><button onclick="showStep(2)">Get Started</button></div>
<div class="step" id="step-2"><h2>Your Account</h2><div class="form-group"><label>Account name</label><input id="setup-name" placeholder="My Business"></div><div class="form-group"><label>SMS Provider</label><select id="setup-provider"><option value="twilio">Twilio</option><option value="sendivo">Sendivo</option><option value="webhook">Generic Webhook</option><option value="none">Skip for now</option></select></div><button onclick="showStep(3)">Next</button></div>
<div class="step" id="step-3"><h2>Twilio Credentials</h2><div id="twilio-fields"><div class="form-group"><label>Account SID</label><input id="setup-twilio-sid" placeholder="ACxxxxxxxxxxxxxxxxxxxxxxxx"><div class="hint">Found in your <a href="https://console.twilio.com" target="_blank">Twilio Console</a></div></div><div class="form-group"><label>Auth Token</label><input id="setup-twilio-token" type="password" placeholder="Your auth token"></div><div class="form-group"><label>Phone Number</label><input id="setup-twilio-phone" placeholder="+15551234567"></div></div><div id="sendivo-fields" style="display:none"><div class="form-group"><label>Sendivo API Key</label><input id="setup-sendivo-key" placeholder="Your Sendivo API key"></div></div><div id="webhook-fields" style="display:none"><div class="form-group"><label>Webhook URL</label><input id="setup-webhook-url" placeholder="https://your-sms-service.com/send"></div></div><button onclick="finishSetup()">Finish Setup</button><button class="btn-secondary" onclick="showStep(2)">Back</button></div>
<div class="step success" id="step-done"><h2>You're all set!</h2><p style="color:#a5aec0;margin-bottom:15px">Your API key (save this):</p><div class="api-key" id="api-key-display"></div><button onclick="location.reload()">Open Dashboard</button></div>
</div></div>
<script>
let currentStep=1;
function showStep(n){document.querySelectorAll('.step').forEach(el=>el.classList.remove('active'));document.getElementById('step-'+n).classList.add('active');document.querySelectorAll('.step-dot').forEach((el,i)=>{el.classList.remove('active','done');if(i+1<n)el.classList.add('done');if(i+1===n)el.classList.add('active')});currentStep=n;const p=document.getElementById('setup-provider').value;document.getElementById('twilio-fields').style.display=p==='twilio'?'block':'none';document.getElementById('sendivo-fields').style.display=p==='sendivo'?'block':'none';document.getElementById('webhook-fields').style.display=p==='webhook'?'block':'none'}
document.getElementById('setup-provider').addEventListener('change',()=>{const p=document.getElementById('setup-provider').value;document.getElementById('twilio-fields').style.display=p==='twilio'?'block':'none';document.getElementById('sendivo-fields').style.display=p==='sendivo'?'block':'none';document.getElementById('webhook-fields').style.display=p==='webhook'?'block':'none'});
async function finishSetup(){const name=document.getElementById('setup-name').value.trim();if(!name){alert('Enter an account name');return}const provider=document.getElementById('setup-provider').value;const body={name};if(provider==='twilio'){body.twilio_sid=document.getElementById('setup-twilio-sid').value;body.twilio_token=document.getElementById('setup-twilio-token').value;body.twilio_phone=document.getElementById('setup-twilio-phone').value}else if(provider==='sendivo'){body.sendivo_key=document.getElementById('setup-sendivo-key').value}else if(provider==='webhook'){body.sms_webhook_url=document.getElementById('setup-webhook-url').value}const r=await fetch('/api/setup',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});const d=await r.json();if(d.api_key){document.getElementById('api-key-display').textContent=d.api_key;document.querySelectorAll('.step').forEach(el=>el.classList.remove('active'));document.getElementById('step-done').classList.add('active');document.querySelectorAll('.step-dot').forEach(el=>el.classList.add('done'))}else{alert(d.error||'Setup failed')}}
</script></body></html>'''

@app.get('/setup')
def setup_page():
    if not needs_setup(): return redirect('/dashboard')
    return render_template_string(SETUP_HTML)

@app.post('/api/setup')
def setup_api():
    if not needs_setup(): return jsonify({'error': 'Already set up'}), 400
    d = request.json or {}
    name = d.get('name', '').strip()
    if not name: return jsonify({'error': 'Name required'}), 400
    api_key = 'ok_' + secrets.token_urlsafe(24)
    c = db()
    c.execute('INSERT INTO accounts(name, api_key, twilio_sid, twilio_token, twilio_phone, sendivo_key, sendivo_base, sms_webhook_url, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)', (name, api_key, d.get('twilio_sid',''), d.get('twilio_token',''), d.get('twilio_phone',''), d.get('sendivo_key',''), d.get('sendivo_base',''), d.get('sms_webhook_url',''), now_iso()))
    c.commit(); c.close()
    session['api_key'] = api_key
    return jsonify({'ok': True, 'api_key': api_key}), 201

# --- Login Page ---

LOGIN_HTML = '''<!DOCTYPE html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>KoldEmail CRM — Login</title>
<style>*{box-sizing:border-box;margin:0;padding:0}body{font-family:system-ui,-apple-system,sans-serif;background:#0a0c12;color:#e4e7ef;min-height:100vh;display:flex;align-items:center;justify-content:center}.login{max-width:400px;width:100%;padding:20px}.logo{text-align:center;margin-bottom:30px}.logo h1{color:#8c72f5;font-size:32px}.logo p{color:#a5aec0;margin-top:5px}.card{background:#121622;border:1px solid #ffffff17;border-radius:16px;padding:30px}.card h2{color:#8c72f5;margin-bottom:20px;font-size:20px}.form-group{margin-bottom:16px}label{display:block;margin-bottom:6px;color:#a5aec0;font-size:14px}input{width:100%;padding:12px;background:#0b0e17;border:1px solid #ffffff20;border-radius:8px;color:#fff;font-size:15px}input:focus{outline:none;border-color:#8c72f5}button{width:100%;padding:14px;background:#8c72f5;color:white;border:0;border-radius:8px;font-size:16px;font-weight:600;cursor:pointer;margin-top:10px}button:hover{background:#7a62e5}.hint{font-size:13px;color:#a5aec0;margin-top:15px;text-align:center}.hint a{color:#8c72f5}.error{background:#ef444420;border:1px solid #ef4444;color:#ef4444;padding:10px;border-radius:8px;margin-bottom:15px;display:none}.success{background:#39ff1420;border:1px solid #39ff14;color:#39ff14;padding:10px;border-radius:8px;margin-bottom:15px;display:none}.code-input{letter-spacing:8px;text-align:center;font-size:24px;font-family:monospace}</style></head><body>
<div class="login"><div class="logo"><h1>KoldEmail CRM</h1><p id="subtitle">Sign in to your account</p></div><div class="card"><div class="error" id="error"></div><div class="success" id="success"></div><div id="email-step"><h2>Enter your email</h2><div class="form-group"><label>Email address</label><input id="email" type="email" placeholder="you@example.com" autofocus></div><button onclick="sendCode()">Send Login Code</button><p class="hint">No password needed. We'll email you a code.</p></div><div id="code-step" style="display:none"><h2>Enter the code</h2><div class="form-group"><label>6-digit code from your email</label><input id="code" class="code-input" maxlength="6" placeholder="000000" autofocus></div><button onclick="verifyCode()">Verify & Sign In</button><p class="hint"><a href="#" onclick="showEmailStep();return false">Use a different email</a></p></div><p class="hint" style="margin-top:20px">Don't have an account? <a href="#" onclick="showRegister();return false">Create one</a></p></div></div>
<script>
let currentEmail='';function showError(m){document.getElementById('error').textContent=m;document.getElementById('error').style.display='block';document.getElementById('success').style.display='none'}function showSuccess(m){document.getElementById('success').textContent=m;document.getElementById('success').style.display='block';document.getElementById('error').style.display='none'}function showEmailStep(){document.getElementById('email-step').style.display='block';document.getElementById('code-step').style.display='none'}function showRegister(){document.getElementById('subtitle').textContent='Create your account';document.querySelector('#email-step h2').textContent='Enter your email';document.querySelector('#email-step button').textContent='Create Account';document.querySelector('#email-step button').onclick=register;document.querySelector('.hint:last-child').innerHTML='Already have an account? <a href="#" onclick="showLogin();return false">Sign in</a>'}function showLogin(){location.reload()}
async function sendCode(){const email=document.getElementById('email').value.trim();if(!email){showError('Enter your email');return}currentEmail=email;const r=await fetch('/api/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({email})});const d=await r.json();if(d.ok){showSuccess('Check your email for a 6-digit code');document.getElementById('email-step').style.display='none';document.getElementById('code-step').style.display='block'}else{showError(d.error||'Failed to send code')}}
async function register(){const email=document.getElementById('email').value.trim();if(!email){showError('Enter your email');return}currentEmail=email;const r=await fetch('/api/auth/register',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({email,name:email.split('@')[0]})});const d=await r.json();if(d.ok){showSuccess('Account created! Check your email for a login code');document.getElementById('email-step').style.display='none';document.getElementById('code-step').style.display='block'}else{showError(d.error||'Registration failed')}}
async function verifyCode(){const code=document.getElementById('code').value.trim();if(!code){showError('Enter the code');return}const r=await fetch('/api/auth/verify',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({email:currentEmail,code})});const d=await r.json();if(d.ok){sessionStorage.setItem('koldemail_api_key',d.api_key);location.href='/dashboard'}else{showError(d.error||'Invalid code')}}
document.getElementById('email').addEventListener('keydown',e=>{if(e.key==='Enter')sendCode()});document.getElementById('code').addEventListener('keydown',e=>{if(e.key==='Enter')verifyCode()});
</script></body></html>'''

@app.get('/login')
def login_page():
    return render_template_string(LOGIN_HTML)

# --- Email Auth ---

@app.post('/api/auth/register')
def auth_register():
    d = request.json or {}
    email = d.get('email', '').strip().lower()
    name = d.get('name', '').strip()
    if not email or '@' not in email: return jsonify({'error': 'Valid email required'}), 400
    c = db()
    user = c.execute('SELECT * FROM users WHERE email=?', (email,)).fetchone()
    if user: c.close(); return jsonify({'error': 'Email already registered. Try logging in.'}), 409
    api_key = 'ok_' + secrets.token_urlsafe(24)
    c.execute('INSERT INTO accounts(name, api_key, created_at) VALUES (?, ?, ?)', (name or email.split('@')[0], api_key, now_iso()))
    account_id = c.execute('SELECT last_insert_rowid()').fetchone()[0]
    c.execute('INSERT INTO users(account_id, email, name, is_admin, created_at) VALUES (?, ?, ?, 1, ?)', (account_id, email, name, now_iso()))
    c.commit()
    code = generate_code()
    expires = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    c.execute('INSERT INTO login_codes(email, code, expires_at, created_at) VALUES (?, ?, ?, ?)', (email, code, expires, now_iso()))
    c.commit(); c.close()
    send_email(email, 'Your KoldEmail CRM login code', f'Your code is: {code}\n\nExpires in 10 minutes.')
    return jsonify({'ok': True, 'message': 'Check your email for a login code'}), 201

@app.post('/api/auth/login')
def auth_login():
    d = request.json or {}
    email = d.get('email', '').strip().lower()
    if not email or '@' not in email: return jsonify({'error': 'Valid email required'}), 400
    c = db()
    user = c.execute('SELECT * FROM users WHERE email=? AND active=1', (email,)).fetchone()
    if not user: c.close(); return jsonify({'error': 'Email not found. Register first.'}), 404
    code = generate_code()
    expires = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    c.execute('INSERT INTO login_codes(email, code, expires_at, created_at) VALUES (?, ?, ?, ?)', (email, code, expires, now_iso()))
    c.commit(); c.close()
    send_email(email, 'Your KoldEmail CRM login code', f'Your code is: {code}\n\nExpires in 10 minutes.')
    return jsonify({'ok': True, 'message': 'Check your email for a login code'})

@app.post('/api/auth/verify')
def auth_verify():
    d = request.json or {}
    email = d.get('email', '').strip().lower()
    code = d.get('code', '').strip()
    if not email or not code: return jsonify({'error': 'Email and code required'}), 400
    c = db()
    row = c.execute('SELECT * FROM login_codes WHERE email=? AND code=? AND used=0 AND expires_at > ? ORDER BY created_at DESC LIMIT 1', (email, code, now_iso())).fetchone()
    if not row: c.close(); return jsonify({'error': 'Invalid or expired code'}), 401
    c.execute('UPDATE login_codes SET used=1 WHERE id=?', (row['id'],))
    user = c.execute('SELECT u.*, a.api_key FROM users u JOIN accounts a ON a.id=u.account_id WHERE u.email=? AND u.active=1', (email,)).fetchone()
    c.commit(); c.close()
    if not user: return jsonify({'error': 'User not found'}), 404
    session['api_key'] = user['api_key']; session['user_email'] = email
    return jsonify({'ok': True, 'api_key': user['api_key'], 'email': email})

# --- Dashboard ---

@app.get('/dashboard')
@require_auth
def dashboard():
    import pathlib
    template_path = pathlib.Path(__file__).parent / 'templates' / 'dashboard.html'
    return render_template_string(template_path.read_text(encoding='utf-8'))

@app.get('/')
def index():
    if needs_setup(): return redirect('/setup')
    if not get_account(): return redirect('/login')
    return redirect('/dashboard')

# --- Sub-Accounts ---

@app.get('/api/accounts')
@require_auth
def list_accounts():
    """List all accounts the current user has access to (own + sub-accounts)."""
    c = db()
    # Get current account
    acct = g.account
    # Get sub-accounts
    subs = c.execute('SELECT id, name, twilio_phone, active, created_at FROM accounts WHERE parent_account_id=? AND active=1 ORDER BY name', (acct['id'],)).fetchall()
    c.close()
    return jsonify({'current': {'id': acct['id'], 'name': acct['name'], 'twilio_phone': acct['twilio_phone']}, 'sub_accounts': [dict(s) for s in subs]})

@app.post('/api/accounts')
@require_auth
def create_sub_account():
    """Create a sub-account under the current account."""
    d = request.json or {}
    name = d.get('name', '').strip()
    if not name: return jsonify({'error': 'Name required'}), 400
    api_key = 'ok_' + secrets.token_urlsafe(24)
    c = db()
    c.execute('INSERT INTO accounts(name, api_key, parent_account_id, twilio_sid, twilio_token, twilio_phone, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)',
              (name, api_key, g.account['id'], d.get('twilio_sid',''), d.get('twilio_token',''), d.get('twilio_phone',''), now_iso()))
    c.commit()
    acct = c.execute('SELECT * FROM accounts WHERE api_key=?', (api_key,)).fetchone()
    c.close()
    return jsonify({'account': dict(acct)}), 201

@app.patch('/api/accounts/<int:account_id>')
@require_auth
def update_sub_account(account_id):
    """Update a sub-account's settings."""
    d = request.json or {}
    c = db()
    # Verify this is a sub-account of the current account
    sub = c.execute('SELECT * FROM accounts WHERE id=? AND parent_account_id=?', (account_id, g.account['id'])).fetchone()
    if not sub: c.close(); return jsonify({'error': 'Not found'}), 404
    allowed = ['name', 'twilio_sid', 'twilio_token', 'twilio_phone', 'sendivo_key', 'sendivo_base', 'sms_webhook_url', 'auto_reply', 'auto_reply_enabled', 'active']
    updates = []
    vals = []
    for k in allowed:
        if k in d:
            updates.append(f'{k}=?')
            vals.append(d[k])
    if not updates: return jsonify({'error': 'No valid fields'}), 400
    vals.append(account_id)
    c.execute(f'UPDATE accounts SET {",".join(updates)} WHERE id=?', vals)
    c.commit()
    acct = c.execute('SELECT * FROM accounts WHERE id=?', (account_id,)).fetchone()
    c.close()
    return jsonify({'account': dict(acct)})

@app.post('/api/accounts/<int:account_id>/switch')
@require_auth
def switch_account(account_id):
    """Switch to a sub-account."""
    c = db()
    sub = c.execute('SELECT * FROM accounts WHERE id=? AND parent_account_id=? AND active=1', (account_id, g.account['id'])).fetchone()
    if not sub: c.close(); return jsonify({'error': 'Not found'}), 404
    c.close()
    session['api_key'] = sub['api_key']
    return jsonify({'ok': True, 'account': {'id': sub['id'], 'name': sub['name']}})

@app.post('/api/accounts/switch-back')
@require_auth
def switch_back():
    """Switch back to the parent account."""
    c = db()
    # Find the parent account
    parent = c.execute('SELECT * FROM accounts WHERE id=(SELECT parent_account_id FROM accounts WHERE api_key=?)', (session.get('api_key'),)).fetchone()
    if not parent:
        # Already on parent
        c.close()
        return jsonify({'ok': True, 'account': {'id': g.account['id'], 'name': g.account['name']}})
    c.close()
    session['api_key'] = parent['api_key']
    return jsonify({'ok': True, 'account': {'id': parent['id'], 'name': parent['name']}})

# --- User Management ---

@app.get('/api/users')
@require_auth
def list_users():
    c = db()
    rows = c.execute('SELECT u.*, a.name as account_name FROM users u JOIN accounts a ON a.id=u.account_id WHERE u.account_id=? OR u.account_id IN (SELECT id FROM accounts WHERE parent_account_id=?) ORDER BY u.created_at', (g.account['id'], g.account['id'])).fetchall()
    c.close()
    return jsonify({'users': [dict(r) for r in rows]})

@app.post('/api/users')
@require_auth
def invite_user():
    d = request.json or {}
    email = d.get('email', '').strip().lower()
    name = d.get('name', '').strip()
    account_id = d.get('account_id', g.account['id'])
    if not email or '@' not in email: return jsonify({'error': 'Valid email required'}), 400
    c = db()
    # Check if user already exists
    existing = c.execute('SELECT * FROM users WHERE email=?', (email,)).fetchone()
    if existing: c.close(); return jsonify({'error': 'User already exists'}), 409
    # Verify the account belongs to this user
    acct = c.execute('SELECT * FROM accounts WHERE id=? AND (id=? OR parent_account_id=?)', (account_id, g.account['id'], g.account['id'])).fetchone()
    if not acct: c.close(); return jsonify({'error': 'Account not found'}), 404
    c.execute('INSERT INTO users(account_id, email, name, is_admin, created_at) VALUES (?, ?, ?, ?, ?)', (account_id, email, name, d.get('is_admin', 0), now_iso()))
    c.commit()
    # Send login code
    code = generate_code()
    expires = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    c.execute('INSERT INTO login_codes(email, code, expires_at, created_at) VALUES (?, ?, ?, ?)', (email, code, expires, now_iso()))
    c.commit(); c.close()
    send_email(email, 'You\'ve been invited to KoldEmail CRM', f'You\'ve been invited to join KoldEmail CRM.\n\nYour login code is: {code}\n\nExpires in 10 minutes.\n\nGo to {os.environ.get("BASE_URL", "https://app.koldemail.com")} to sign in.')
    return jsonify({'ok': True, 'message': 'User invited'}), 201

@app.delete('/api/users/<int:user_id>')
@require_auth
def remove_user(user_id):
    c = db()
    user = c.execute('SELECT * FROM users WHERE id=? AND account_id=?', (user_id, g.account['id'])).fetchone()
    if not user: c.close(); return jsonify({'error': 'Not found'}), 404
    c.execute('UPDATE users SET active=0 WHERE id=?', (user_id,))
    c.commit(); c.close()
    return jsonify({'ok': True})

# --- Account Info ---

@app.get('/api/me')
@require_auth
def me():
    a = g.account
    return jsonify({'id': a['id'], 'name': a['name'], 'twilio_phone': a['twilio_phone'], 'auto_reply_enabled': bool(a['auto_reply_enabled']), 'ai_enabled': bool(a['ai_enabled'])})

# --- Contacts API ---

@app.get('/api/contacts')
@require_auth
def list_contacts():
    c = db()
    q = request.args.get('q', '')
    tag = request.args.get('tag', '')
    source = request.args.get('source', '')
    dnd = request.args.get('dnd', '')
    sql = 'SELECT * FROM contacts WHERE account_id=?'
    params = [g.account['id']]
    if q:
        sql += ' AND (name LIKE ? OR phone LIKE ? OR email LIKE ?)'
        params.extend([f'%{q}%', f'%{q}%', f'%{q}%'])
    if tag:
        sql += ' AND tags LIKE ?'
        params.append(f'%{tag}%')
    if source:
        sql += ' AND source = ?'
        params.append(source)
    if dnd != '':
        sql += ' AND dnd = ?'
        params.append(int(dnd))
    sql += ' ORDER BY created_at DESC LIMIT 500'
    rows = c.execute(sql, params).fetchall()
    # Get tags for each contact
    result = []
    for r in rows:
        tags = c.execute('SELECT t.name, t.color FROM tags t JOIN contact_tags ct ON ct.tag_id=t.id WHERE ct.contact_id=?', (r['id'],)).fetchall()
        result.append({**dict(r), 'tag_list': [dict(t) for t in tags]})
    c.close()
    return jsonify({'contacts': result})

@app.post('/api/contacts')
@require_auth
def create_contact():
    d = request.json or request.form
    name = d.get('name', '').strip()
    phone = normalize_phone(d.get('phone', ''))
    email = d.get('email', '').strip()
    source = d.get('source', 'manual')
    tags = d.get('tags', '')
    notes = d.get('notes', '')
    custom_fields = json.dumps(d.get('custom_fields', {}))
    c = db()
    c.execute('INSERT INTO contacts(account_id, name, phone, email, source, tags, notes, custom_fields, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)', (g.account['id'], name, phone, email, source, tags, notes, custom_fields, now_iso()))
    c.commit()
    cid = c.execute('SELECT last_insert_rowid()').fetchone()[0]
    c.close()
    trigger_workflows('contact_created', cid, g.account['id'])
    return jsonify({'id': cid}), 201

@app.patch('/api/contacts/<int:contact_id>')
@require_auth
def update_contact(contact_id):
    d = request.json or {}
    allowed = ['name', 'phone', 'email', 'tags', 'notes', 'dnd']
    updates = []
    vals = []
    for k in allowed:
        if k in d:
            updates.append(f'{k}=?')
            vals.append(d[k])
    if 'custom_fields' in d:
        updates.append('custom_fields=?')
        vals.append(json.dumps(d['custom_fields']))
    if not updates: return jsonify({'error': 'No valid fields'}), 400
    vals.append(contact_id)
    vals.append(g.account['id'])
    c = db()
    c.execute(f'UPDATE contacts SET {",".join(updates)} WHERE id=? AND account_id=?', vals)
    c.commit(); c.close()
    return jsonify({'ok': True})

@app.delete('/api/contacts/<int:contact_id>')
@require_auth
def delete_contact(contact_id):
    c = db()
    c.execute('DELETE FROM contacts WHERE id=? AND account_id=?', (contact_id, g.account['id']))
    c.execute('DELETE FROM contact_tags WHERE contact_id=?', (contact_id,))
    c.commit(); c.close()
    return jsonify({'ok': True})

@app.post('/api/contacts/bulk')
@require_auth
def bulk_contacts():
    d = request.json or {}
    action = d.get('action', '')
    contact_ids = d.get('contact_ids', [])
    if not contact_ids: return jsonify({'error': 'No contacts selected'}), 400
    c = db()
    if action == 'delete':
        for cid in contact_ids:
            c.execute('DELETE FROM contacts WHERE id=? AND account_id=?', (cid, g.account['id']))
            c.execute('DELETE FROM contact_tags WHERE contact_id=?', (cid,))
        c.commit(); c.close()
        return jsonify({'ok': True, 'deleted': len(contact_ids)})
    if action == 'add_tag':
        tag_name = d.get('tag', '')
        if not tag_name: return jsonify({'error': 'Tag required'}), 400
        tag = c.execute('SELECT * FROM tags WHERE account_id=? AND name=?', (g.account['id'], tag_name)).fetchone()
        if not tag:
            c.execute('INSERT INTO tags(account_id, name, created_at) VALUES (?, ?, ?)', (g.account['id'], tag_name, now_iso()))
            tag = c.execute('SELECT * FROM tags WHERE account_id=? AND name=?', (g.account['id'], tag_name)).fetchone()
        for cid in contact_ids:
            c.execute('INSERT OR IGNORE INTO contact_tags(contact_id, tag_id) VALUES (?, ?)', (cid, tag['id']))
        c.commit(); c.close()
        return jsonify({'ok': True, 'tagged': len(contact_ids)})
    if action == 'dnd':
        dnd = d.get('dnd', 1)
        for cid in contact_ids:
            c.execute('UPDATE contacts SET dnd=? WHERE id=? AND account_id=?', (dnd, cid, g.account['id']))
        c.commit(); c.close()
        return jsonify({'ok': True, 'updated': len(contact_ids)})
    c.close()
    return jsonify({'error': 'Unknown action'}), 400

# --- Tags ---

@app.get('/api/tags')
@require_auth
def list_tags():
    c = db()
    rows = c.execute('SELECT t.*, COUNT(ct.contact_id) as contact_count FROM tags t LEFT JOIN contact_tags ct ON ct.tag_id=t.id WHERE t.account_id=? GROUP BY t.id ORDER BY t.name', (g.account['id'],)).fetchall()
    c.close()
    return jsonify({'tags': [dict(r) for r in rows]})

@app.post('/api/tags')
@require_auth
def create_tag():
    d = request.json or {}
    name = d.get('name', '').strip()
    color = d.get('color', '#8c72f5')
    if not name: return jsonify({'error': 'Name required'}), 400
    c = db()
    c.execute('INSERT INTO tags(account_id, name, color, created_at) VALUES (?, ?, ?, ?)', (g.account['id'], name, color, now_iso()))
    c.commit(); c.close()
    return jsonify({'ok': True}), 201

# --- Campaigns ---

@app.get('/api/campaigns')
@require_auth
def list_campaigns():
    c = db()
    rows = c.execute('SELECT * FROM campaigns WHERE account_id=? ORDER BY created_at DESC LIMIT 50', (g.account['id'],)).fetchall()
    c.close()
    return jsonify({'campaigns': [dict(r) for r in rows]})

@app.post('/api/campaigns')
@require_auth
def create_campaign():
    d = request.json or {}
    name = d.get('name', '').strip()
    message = d.get('message', '').strip()
    contact_ids = d.get('contact_ids', [])
    drip_size = d.get('drip_size', 0)
    drip_interval = d.get('drip_interval', 0)
    if not name or not message: return jsonify({'error': 'Name and message required'}), 400
    cid = secrets.token_hex(8)
    c = db()
    c.execute('INSERT INTO campaigns(id, account_id, name, message, status, drip_size, drip_interval, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)', (cid, g.account['id'], name, message, 'draft', drip_size, drip_interval, now_iso()))
    for contact_id in contact_ids:
        c.execute('INSERT INTO campaign_contacts(campaign_id, contact_id) VALUES (?, ?)', (cid, contact_id))
    c.commit(); c.close()
    return jsonify({'id': cid}), 201

@app.post('/api/campaigns/<campaign_id>/send')
@require_auth
def send_campaign(campaign_id):
    sms = get_sms_provider(g.account)
    if not sms: return jsonify({'error': 'No SMS provider configured'}), 503
    c = db()
    camp = c.execute('SELECT * FROM campaigns WHERE id=? AND account_id=?', (campaign_id, g.account['id'])).fetchone()
    if not camp: c.close(); return jsonify({'error': 'Not found'}), 404
    rows = c.execute('SELECT cc.*, ct.phone, ct.name, ct.dnd FROM campaign_contacts cc JOIN contacts ct ON ct.id=cc.contact_id WHERE cc.campaign_id=? AND cc.status=? AND ct.dnd=0', (campaign_id, 'pending')).fetchall()
    sent = 0
    drip_size = camp['drip_size'] or 0
    drip_interval = camp['drip_interval'] or 0
    for i, row in enumerate(rows):
        try:
            if row['phone']:
                msg = camp['message'].replace('{name}', row['name'] or 'there').replace('{first_name}', (row['name'] or 'there').split()[0])
                sms.send(row['phone'], msg)
                c.execute('UPDATE campaign_contacts SET status=?, sent_at=? WHERE id=?', ('sent', now_iso(), row['id']))
                sent += 1
                # Drip mode
                if drip_size and drip_interval and (i + 1) % drip_size == 0 and i + 1 < len(rows):
                    time.sleep(drip_interval * 60)
        except Exception as e:
            c.execute('UPDATE campaign_contacts SET status=? WHERE id=?', (f'failed: {e}', row['id']))
    c.execute('UPDATE campaigns SET status=?, sent_count=? WHERE id=?', ('sent', sent, campaign_id))
    c.commit(); c.close()
    return jsonify({'sent': sent})

# --- Conversations ---

@app.get('/api/conversations')
@require_auth
def list_conversations():
    c = db()
    rows = c.execute('SELECT cv.*, ct.name, ct.phone FROM conversations cv JOIN contacts ct ON ct.id=cv.contact_id WHERE cv.account_id=? ORDER BY cv.last_at DESC LIMIT 100', (g.account['id'],)).fetchall()
    c.close()
    return jsonify({'conversations': [dict(r) for r in rows]})

@app.get('/api/conversations/<int:conv_id>')
@require_auth
def get_conversation(conv_id):
    c = db()
    conv = c.execute('SELECT cv.*, ct.name, ct.phone FROM conversations cv JOIN contacts ct ON ct.id=cv.contact_id WHERE cv.id=? AND cv.account_id=?', (conv_id, g.account['id'])).fetchone()
    if not conv: c.close(); return jsonify({'error': 'Not found'}), 404
    msgs = c.execute('SELECT * FROM messages WHERE conversation_id=? ORDER BY sent_at', (conv_id,)).fetchall()
    c.execute('UPDATE conversations SET unread=0 WHERE id=?', (conv_id,))
    c.commit(); c.close()
    return jsonify({'conversation': dict(conv), 'messages': [dict(m) for m in msgs]})

@app.post('/api/conversations/<int:conv_id>/reply')
@require_auth
def reply_conversation(conv_id):
    body = (request.json or {}).get('body', '').strip()
    if not body: return jsonify({'error': 'Body required'}), 400
    c = db()
    conv = c.execute('SELECT cv.*, ct.phone FROM conversations cv JOIN contacts ct ON ct.id=cv.contact_id WHERE cv.id=? AND cv.account_id=?', (conv_id, g.account['id'])).fetchone()
    if not conv: c.close(); return jsonify({'error': 'Not found'}), 404
    sms = get_sms_provider(g.account)
    if sms and conv['phone']:
        sms.send(conv['phone'], body)
    c.execute('INSERT INTO messages(conversation_id, direction, body, sent_at) VALUES (?, ?, ?, ?)', (conv_id, 'outbound', body, now_iso()))
    c.execute('UPDATE conversations SET last_message=?, last_direction=?, last_at=? WHERE id=?', (body, 'outbound', now_iso(), conv_id))
    c.commit(); c.close()
    return jsonify({'ok': True})

# --- Forms ---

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
    if not name: return jsonify({'error': 'Name required'}), 400
    form_key = secrets.token_urlsafe(8)
    c = db()
    c.execute('INSERT INTO forms(account_id, form_key, name, auto_reply, auto_reply_enabled, created_at) VALUES (?, ?, ?, ?, ?, ?)', (g.account['id'], form_key, name, d.get('auto_reply', ''), 1 if d.get('auto_reply') else 0, now_iso()))
    c.commit(); c.close()
    base = os.environ.get('BASE_URL', request.host_url.rstrip('/'))
    return jsonify({'form_key': form_key, 'url': f'{base}/api/forms/{form_key}/submit'}), 201

@app.post('/api/forms/<form_key>/submit')
def form_submit(form_key):
    c = db()
    form = c.execute('SELECT f.*, a.auto_reply as acct_auto_reply, a.auto_reply_enabled as acct_auto_reply_enabled FROM forms f JOIN accounts a ON a.id=f.account_id WHERE f.form_key=?', (form_key,)).fetchone()
    if not form: c.close(); return jsonify({'error': 'Form not found'}), 404
    account_id = form['account_id']
    d = request.json or request.form
    name = d.get('name', d.get('full_name', '')).strip()
    phone = normalize_phone(d.get('phone', d.get('phone_number', '')))
    email = d.get('email', d.get('email_address', '')).strip()
    message = d.get('message', d.get('body', '')).strip()
    source = f'form:{form_key}'
    c.execute('INSERT INTO contacts(account_id, name, phone, email, source, created_at) VALUES (?, ?, ?, ?, ?, ?)', (account_id, name, phone, email, source, now_iso()))
    contact_id = c.execute('SELECT last_insert_rowid()').fetchone()[0]
    if message:
        conv = get_or_create_conversation(c, account_id, contact_id)
        c.execute('UPDATE conversations SET last_message=?, last_direction=?, last_at=?, unread=1 WHERE id=?', (message, 'inbound', now_iso(), conv['id']))
        c.execute('INSERT INTO messages(conversation_id, direction, body, sent_at) VALUES (?, ?, ?, ?)', (conv['id'], 'inbound', message, now_iso()))
    c.commit()
    auto_reply = form['auto_reply'] or form['acct_auto_reply']
    auto_reply_enabled = form['auto_reply_enabled'] or form['acct_auto_reply_enabled']
    if auto_reply and auto_reply_enabled and phone:
        acct = c.execute('SELECT * FROM accounts WHERE id=?', (account_id,)).fetchone()
        sms = get_sms_provider(acct)
        if sms:
            try: sms.send(phone, auto_reply)
            except Exception: pass
    c.close()
    trigger_workflows('form_submitted', contact_id, account_id, {'form_key': form_key})
    if request.headers.get('Content-Type', '').startswith('application/json'):
        return jsonify({'ok': True, 'contact_id': contact_id})
    return redirect(d.get('redirect', '/'))

# --- Workflows ---

@app.get('/api/workflows')
@require_auth
def list_workflows():
    c = db()
    rows = c.execute('SELECT w.*, COUNT(DISTINCT we.id) as enrollment_count FROM workflows w LEFT JOIN workflow_enrollments we ON we.workflow_id=w.id WHERE w.account_id=? GROUP BY w.id ORDER BY w.created_at DESC', (g.account['id'],)).fetchall()
    c.close()
    return jsonify({'workflows': [dict(r) for r in rows]})

@app.post('/api/workflows')
@require_auth
def create_workflow():
    d = request.json or {}
    name = d.get('name', '').strip()
    trigger_type = d.get('trigger_type', '')
    trigger_config = json.dumps(d.get('trigger_config', {}))
    steps = json.dumps(d.get('steps', []))
    if not name or not trigger_type: return jsonify({'error': 'Name and trigger required'}), 400
    wid = secrets.token_hex(8)
    c = db()
    c.execute('INSERT INTO workflows(id, account_id, name, trigger_type, trigger_config, steps, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)', (wid, g.account['id'], name, trigger_type, trigger_config, steps, 'draft', now_iso()))
    c.commit(); c.close()
    return jsonify({'id': wid}), 201

@app.patch('/api/workflows/<workflow_id>')
@require_auth
def update_workflow(workflow_id):
    d = request.json or {}
    allowed = ['name', 'trigger_type', 'trigger_config', 'steps', 'status']
    updates = []
    vals = []
    for k in allowed:
        if k in d:
            updates.append(f'{k}=?')
            vals.append(json.dumps(d[k]) if k in ('trigger_config', 'steps') else d[k])
    if not updates: return jsonify({'error': 'No valid fields'}), 400
    vals.append(workflow_id)
    vals.append(g.account['id'])
    c = db()
    c.execute(f'UPDATE workflows SET {",".join(updates)} WHERE id=? AND account_id=?', vals)
    c.commit(); c.close()
    return jsonify({'ok': True})

@app.get('/api/workflows/<workflow_id>/logs')
@require_auth
def workflow_logs(workflow_id):
    c = db()
    rows = c.execute('SELECT wl.*, we.contact_id, ct.name as contact_name FROM workflow_logs wl JOIN workflow_enrollments we ON we.id=wl.enrollment_id JOIN contacts ct ON ct.id=we.contact_id WHERE we.workflow_id=? ORDER BY wl.executed_at DESC LIMIT 100', (workflow_id,)).fetchall()
    c.close()
    return jsonify({'logs': [dict(r) for r in rows]})

# --- AI Settings ---

@app.patch('/api/settings/ai')
@require_auth
def update_ai_settings():
    d = request.json or {}
    allowed = ['ai_provider', 'ai_key', 'ai_model', 'ai_prompt', 'ai_enabled']
    updates = []
    vals = []
    for k in allowed:
        if k in d:
            updates.append(f'{k}=?')
            vals.append(d[k])
    if not updates: return jsonify({'error': 'No valid fields'}), 400
    vals.append(g.account['id'])
    c = db()
    c.execute(f'UPDATE accounts SET {",".join(updates)} WHERE id=?', vals)
    c.commit(); c.close()
    return jsonify({'ok': True})

# --- Smart Lists ---

@app.get('/api/smart-lists')
@require_auth
def list_smart_lists():
    c = db()
    rows = c.execute('SELECT * FROM smart_lists WHERE account_id=? ORDER BY created_at DESC', (g.account['id'],)).fetchall()
    result = []
    for r in rows:
        filters = json.loads(r['filters'])
        # Count matching contacts
        sql = 'SELECT COUNT(*) FROM contacts WHERE account_id=?'
        params = [g.account['id']]
        if filters.get('q'):
            sql += ' AND (name LIKE ? OR phone LIKE ? OR email LIKE ?)'
            params.extend([f"%{filters['q']}%"]*3)
        if filters.get('tag'):
            sql += ' AND tags LIKE ?'
            params.append(f"%{filters['tag']}%")
        if filters.get('source'):
            sql += ' AND source = ?'
            params.append(filters['source'])
        if filters.get('dnd') is not None:
            sql += ' AND dnd = ?'
            params.append(filters['dnd'])
        count = c.execute(sql, params).fetchone()[0]
        result.append({**dict(r), 'contact_count': count})
    c.close()
    return jsonify({'smart_lists': result})

@app.post('/api/smart-lists')
@require_auth
def create_smart_list():
    d = request.json or {}
    name = d.get('name', '').strip()
    filters = json.dumps(d.get('filters', {}))
    if not name: return jsonify({'error': 'Name required'}), 400
    sid = secrets.token_hex(8)
    c = db()
    c.execute('INSERT INTO smart_lists(id, account_id, name, filters, created_at) VALUES (?, ?, ?, ?, ?)', (sid, g.account['id'], name, filters, now_iso()))
    c.commit(); c.close()
    return jsonify({'id': sid}), 201

@app.delete('/api/smart-lists/<list_id>')
@require_auth
def delete_smart_list(list_id):
    c = db()
    c.execute('DELETE FROM smart_lists WHERE id=? AND account_id=?', (list_id, g.account['id']))
    c.commit(); c.close()
    return jsonify({'ok': True})

# --- Templates ---

@app.get('/api/templates')
@require_auth
def list_templates():
    c = db()
    rows = c.execute('SELECT * FROM templates WHERE account_id=? ORDER BY created_at DESC', (g.account['id'],)).fetchall()
    c.close()
    return jsonify({'templates': [dict(r) for r in rows]})

@app.post('/api/templates')
@require_auth
def create_template():
    d = request.json or {}
    name = d.get('name', '').strip()
    body = d.get('body', '').strip()
    if not name or not body: return jsonify({'error': 'Name and body required'}), 400
    c = db()
    c.execute('INSERT INTO templates(account_id, name, body, created_at) VALUES (?, ?, ?, ?)', (g.account['id'], name, body, now_iso()))
    c.commit(); c.close()
    return jsonify({'ok': True}), 201

@app.delete('/api/templates/<int:template_id>')
@require_auth
def delete_template(template_id):
    c = db()
    c.execute('DELETE FROM templates WHERE id=? AND account_id=?', (template_id, g.account['id']))
    c.commit(); c.close()
    return jsonify({'ok': True})

# --- Contact Detail ---

@app.get('/api/contacts/<int:contact_id>')
@require_auth
def get_contact(contact_id):
    c = db()
    contact = c.execute('SELECT * FROM contacts WHERE id=? AND account_id=?', (contact_id, g.account['id'])).fetchone()
    if not contact: c.close(); return jsonify({'error': 'Not found'}), 404
    tags = c.execute('SELECT t.* FROM tags t JOIN contact_tags ct ON ct.tag_id=t.id WHERE ct.contact_id=?', (contact_id,)).fetchall()
    notes = c.execute('SELECT * FROM notes WHERE contact_id=? ORDER BY created_at DESC', (contact_id,)).fetchall()
    tasks = c.execute('SELECT * FROM tasks WHERE contact_id=? AND done=0 ORDER BY due_at', (contact_id,)).fetchall()
    activity = c.execute('SELECT * FROM activity_log WHERE contact_id=? ORDER BY created_at DESC LIMIT 50', (contact_id,)).fetchall()
    conv = c.execute('SELECT * FROM conversations WHERE contact_id=? AND account_id=?', (contact_id, g.account['id'])).fetchone()
    messages = []
    if conv:
        messages = c.execute('SELECT * FROM messages WHERE conversation_id=? ORDER BY sent_at', (conv['id'],)).fetchall()
    c.close()
    return jsonify({
        'contact': dict(contact),
        'tags': [dict(t) for t in tags],
        'notes': [dict(n) for n in notes],
        'tasks': [dict(t) for t in tasks],
        'activity': [dict(a) for a in activity],
        'messages': [dict(m) for m in messages]
    })

@app.post('/api/contacts/<int:contact_id>/notes')
@require_auth
def add_note(contact_id):
    body = (request.json or {}).get('body', '').strip()
    if not body: return jsonify({'error': 'Body required'}), 400
    c = db()
    c.execute('INSERT INTO notes(contact_id, account_id, body, created_at) VALUES (?, ?, ?, ?)', (contact_id, g.account['id'], body, now_iso()))
    log_activity(c, contact_id, g.account['id'], 'note', body[:100])
    c.commit(); c.close()
    return jsonify({'ok': True}), 201

@app.post('/api/contacts/<int:contact_id>/tasks')
@require_auth
def add_task(contact_id):
    d = request.json or {}
    title = d.get('title', '').strip()
    due_at = d.get('due_at', '')
    if not title: return jsonify({'error': 'Title required'}), 400
    c = db()
    c.execute('INSERT INTO tasks(contact_id, account_id, title, due_at, created_at) VALUES (?, ?, ?, ?, ?)', (contact_id, g.account['id'], title, due_at, now_iso()))
    log_activity(c, contact_id, g.account['id'], 'task', title[:100])
    c.commit(); c.close()
    return jsonify({'ok': True}), 201

@app.post('/api/tasks/<int:task_id>/done')
@require_auth
def complete_task(task_id):
    c = db()
    c.execute('UPDATE tasks SET done=1 WHERE id=? AND account_id=?', (task_id, g.account['id']))
    c.commit(); c.close()
    return jsonify({'ok': True})

# --- Activity Log ---

def log_activity(c, contact_id, account_id, type_, detail=''):
    c.execute('INSERT INTO activity_log(contact_id, account_id, type, detail, created_at) VALUES (?, ?, ?, ?, ?)', (contact_id, account_id, type_, detail, now_iso()))

# --- CSV Import/Export ---

@app.get('/api/contacts/export')
@require_auth
def export_contacts():
    c = db()
    rows = c.execute('SELECT * FROM contacts WHERE account_id=? ORDER BY created_at DESC', (g.account['id'],)).fetchall()
    c.close()
    import csv
    import io
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['name', 'phone', 'email', 'source', 'tags', 'notes', 'created_at'])
    for r in rows:
        writer.writerow([r['name'], r['phone'], r['email'], r['source'], r['tags'], r['notes'], r['created_at']])
    return output.getvalue(), 200, {'Content-Type': 'text/csv', 'Content-Disposition': 'attachment; filename=contacts.csv'}

@app.post('/api/contacts/import')
@require_auth
def import_contacts():
    import csv
    import io
    if 'file' not in request.files: return jsonify({'error': 'No file'}), 400
    f = request.files['file']
    if not f.filename.endswith('.csv'): return jsonify({'error': 'CSV only'}), 400
    stream = io.StringIO(f.stream.read().decode('utf-8'))
    reader = csv.DictReader(stream)
    c = db()
    imported = 0
    for row in reader:
        name = row.get('name', row.get('Name', '')).strip()
        phone = normalize_phone(row.get('phone', row.get('Phone', '')))
        email = row.get('email', row.get('Email', '')).strip()
        source = row.get('source', row.get('Source', 'csv-import')).strip()
        tags = row.get('tags', row.get('Tags', '')).strip()
        notes = row.get('notes', row.get('Notes', '')).strip()
        if phone or email:
            c.execute('INSERT INTO contacts(account_id, name, phone, email, source, tags, notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)', (g.account['id'], name, phone, email, source, tags, notes, now_iso()))
            imported += 1
    c.commit(); c.close()
    return jsonify({'imported': imported}), 201

# --- Scheduled Campaigns ---

@app.post('/api/campaigns/<campaign_id>/schedule')
@require_auth
def schedule_campaign(campaign_id):
    d = request.json or {}
    scheduled_at = d.get('scheduled_at', '')
    if not scheduled_at: return jsonify({'error': 'scheduled_at required'}), 400
    c = db()
    c.execute('UPDATE campaigns SET status=? WHERE id=? AND account_id=?', ('scheduled:' + scheduled_at, campaign_id, g.account['id']))
    c.commit(); c.close()
    return jsonify({'ok': True})

# --- Campaign Analytics ---

@app.get('/api/campaigns/<campaign_id>/analytics')
@require_auth
def campaign_analytics(campaign_id):
    c = db()
    total = c.execute('SELECT COUNT(*) FROM campaign_contacts WHERE campaign_id=?', (campaign_id,)).fetchone()[0]
    sent = c.execute("SELECT COUNT(*) FROM campaign_contacts WHERE campaign_id=? AND status='sent'", (campaign_id,)).fetchone()[0]
    failed = c.execute("SELECT COUNT(*) FROM campaign_contacts WHERE campaign_id=? AND status LIKE 'failed%'", (campaign_id,)).fetchone()[0]
    pending = c.execute("SELECT COUNT(*) FROM campaign_contacts WHERE campaign_id=? AND status='pending'", (campaign_id,)).fetchone()[0]
    # Count replies from contacts in this campaign
    replied = c.execute('''SELECT COUNT(DISTINCT cc.contact_id) FROM campaign_contacts cc
                           JOIN conversations cv ON cv.contact_id=cc.contact_id AND cv.account_id=?
                           JOIN messages m ON m.conversation_id=cv.id AND m.direction='inbound'
                           WHERE cc.campaign_id=? AND m.sent_at > cc.sent_at''', (g.account['id'], campaign_id)).fetchone()[0]
    c.close()
    return jsonify({'total': total, 'sent': sent, 'failed': failed, 'pending': pending, 'replied': replied, 'reply_rate': round(replied/sent*100, 1) if sent else 0})

# --- Workflow Templates ---

WORKFLOW_TEMPLATES = [
    {'name': 'Welcome Sequence', 'trigger_type': 'contact_created', 'steps': [{'action': 'send_sms', 'config': {'message': 'Hi {first_name}! Thanks for reaching out. We\'ll be in touch soon.'}}, {'action': 'wait', 'config': {'minutes': 1440}}, {'action': 'send_sms', 'config': {'message': 'Hi {first_name}, just checking in. Do you have any questions?'}}]},
    {'name': 'Form Follow-Up', 'trigger_type': 'form_submitted', 'steps': [{'action': 'send_sms', 'config': {'message': 'Thanks for your inquiry! We\'ll get back to you within 24 hours.'}}, {'action': 'wait', 'config': {'minutes': 60}}, {'action': 'send_sms', 'config': {'message': 'Hi {first_name}, following up on your form submission. Can we help?'}}]},
    {'name': 'No-Reply Follow-Up', 'trigger_type': 'customer_replied', 'steps': [{'action': 'wait', 'config': {'minutes': 2880}}, {'action': 'send_sms', 'config': {'message': 'Hi {first_name}, just wanted to make sure you got our last message. Any questions?'}}]},
    {'name': 'Appointment Reminder', 'trigger_type': 'tag_added', 'trigger_config': {'tag': 'appointment-booked'}, 'steps': [{'action': 'send_sms', 'config': {'message': 'Reminder: Your appointment is coming up. Reply CONFIRM to confirm.'}}, {'action': 'wait', 'config': {'minutes': 1440}}, {'action': 'send_sms', 'config': {'message': 'Your appointment is tomorrow. See you then!'}}]},
]

@app.get('/api/workflow-templates')
@require_auth
def list_workflow_templates():
    return jsonify({'templates': WORKFLOW_TEMPLATES})

# --- STOP Keyword Handling ---

def check_stop_keywords(body, account_id, contact_id, phone):
    """Auto-DNC contacts who reply with STOP keywords."""
    stop_words = ['stop', 'unsubscribe', 'opt out', 'opt-out', 'optout', 'quit', 'cancel', 'end', 'remove me', 'do not contact']
    if body.lower().strip() in stop_words:
        c = db()
        c.execute('UPDATE contacts SET dnd=1 WHERE id=?', (contact_id,))
        c.execute('INSERT INTO blocked_numbers(account_id, phone, reason, created_at) VALUES (?, ?, ?, ?)', (account_id, phone, 'STOP keyword', now_iso()))
        log_activity(c, contact_id, account_id, 'dnd', f'Auto-DNC: replied "{body}"')
        c.commit(); c.close()
        return True
    return False

# --- Twilio Webhook ---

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
        c.execute('INSERT INTO contacts(account_id, name, phone, source, created_at) VALUES (?, ?, ?, ?, ?)', (account_id, '', phone, 'sms-inbound', now_iso()))
        contact_id = c.execute('SELECT last_insert_rowid()').fetchone()[0]
    else:
        contact_id = contact['id']
    conv = get_or_create_conversation(c, account_id, contact_id)
    c.execute('UPDATE conversations SET last_message=?, last_direction=?, last_at=?, unread=1 WHERE id=?', (body, 'inbound', now_iso(), conv['id']))
    c.execute('INSERT INTO messages(conversation_id, direction, body, sent_at) VALUES (?, ?, ?, ?)', (conv['id'], 'inbound', body, now_iso()))
    c.commit(); c.close()
    # Auto-DNC on STOP keywords
    check_stop_keywords(body, account_id, contact_id, phone)
    trigger_workflows('customer_replied', contact_id, account_id)
    # AI auto-reply if enabled
    if acct['ai_enabled'] and acct['ai_key']:
        try:
            msgs = c.execute('SELECT * FROM messages WHERE conversation_id=? ORDER BY sent_at DESC LIMIT 10', (conv['id'],)).fetchall()
            reply = ai_generate_reply(acct, list(reversed(msgs)), contact['name'] if contact else '')
            if reply:
                sms = get_sms_provider(acct)
                if sms:
                    sms.send(phone, reply)
                    c2 = db()
                    c2.execute('INSERT INTO messages(conversation_id, direction, body, sent_at) VALUES (?, ?, ?, ?)', (conv['id'], 'outbound', reply, now_iso()))
                    c2.execute('UPDATE conversations SET last_message=?, last_direction=?, last_at=? WHERE id=?', (reply, 'outbound', now_iso(), conv['id']))
                    c2.commit(); c2.close()
        except Exception as e:
            print(f'[AI] Auto-reply error: {e}')
    return '<?xml version="1.0" encoding="UTF-8"?><Response></Response>', 200, {'Content-Type': 'text/xml'}

# --- Health ---

@app.get('/health')
def health():
    return jsonify({'ok': True, 'service': 'koldemail', 'time': now_iso()})

# --- Dashboard HTML (loaded from separate file to keep app.py manageable) ---


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=False)
