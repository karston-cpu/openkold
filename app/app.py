"""KoldEmail CRM — self-hosted outreach CRM (GoHighLevel-style).

Single-process Flask app. Background threads run workflows, campaigns and CSV
imports, so run exactly ONE process (python app/app.py, or gunicorn -w 1).
"""
import os
import re
import io
import csv
import json
import hmac
import hashlib
import sqlite3
import secrets
import smtplib
import requests
import threading
import time
import traceback
from pathlib import Path
import html as _html
from email.mime.text import MIMEText
from email.utils import formataddr, formatdate, make_msgid
from datetime import datetime, timezone, timedelta
from functools import wraps
from flask import Flask, request, jsonify, render_template_string, redirect, g, session, Response

BASE_DIR = Path(__file__).resolve().parent
ROOT_DIR = BASE_DIR.parent

try:
    from dotenv import load_dotenv
    load_dotenv(ROOT_DIR / '.env')
except Exception:
    pass

app = Flask(__name__, static_folder=str(BASE_DIR / 'static'), static_url_path='/static')

try:
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
except Exception:
    pass

# --- Paths / config ---

_db_url = os.environ.get('DATABASE_URL', 'sqlite:///data/koldemail.db').replace('sqlite:///', '')
DB_PATH = _db_url if os.path.isabs(_db_url) else str((Path.cwd() / _db_url).resolve())
DATA_DIR = os.path.dirname(DB_PATH) or 'data'
os.makedirs(DATA_DIR, exist_ok=True)
IMPORT_DIR = os.path.join(DATA_DIR, 'imports')
os.makedirs(IMPORT_DIR, exist_ok=True)


def _load_secret_key():
    key = os.environ.get('SECRET_KEY', '').strip()
    if key and key != 'change-me-to-a-random-string':
        return key
    path = os.path.join(DATA_DIR, '.secret_key')
    try:
        with open(path) as f:
            key = f.read().strip()
        if key:
            return key
    except FileNotFoundError:
        pass
    key = secrets.token_hex(32)
    with open(path, 'w') as f:
        f.write(key)
    return key


BASE_URL = os.environ.get('BASE_URL', '').rstrip('/')
app.secret_key = _load_secret_key()
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=BASE_URL.startswith('https://'),
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
    MAX_CONTENT_LENGTH=50 * 1024 * 1024,
)
ALLOW_SIGNUP = os.environ.get('ALLOW_SIGNUP', 'true').lower() in ('1', 'true', 'yes')


def base_url():
    return BASE_URL or request.host_url.rstrip('/')

# --- Time helpers ---


def now_dt():
    return datetime.now(timezone.utc)


def now_iso():
    return now_dt().isoformat(timespec='seconds')


def parse_iso(s):
    if not s:
        return None
    try:
        s = str(s).strip().replace('Z', '+00:00')
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def to_iso(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec='seconds')


DATE_FORMATS = ['%Y-%m-%d', '%m/%d/%Y', '%m/%d/%y', '%m-%d-%Y', '%d.%m.%Y', '%Y/%m/%d', '%b %d %Y', '%B %d %Y', '%b %d, %Y', '%B %d, %Y']


def normalize_date(v):
    """Return YYYY-MM-DD, or the original string if it can't be parsed."""
    s = str(v or '').strip()
    if not s:
        return ''
    if 'T' in s and len(s) > 10:
        s = s[:10]
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return s


def tz_for(account):
    name = ''
    try:
        name = account['timezone'] or ''
    except Exception:
        pass
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name or 'America/New_York')
    except Exception:
        return timezone.utc

# --- Database ---


def db():
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON')
    c.execute('PRAGMA busy_timeout=30000')
    return c


SCHEMA = '''
CREATE TABLE IF NOT EXISTS accounts (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, api_key TEXT UNIQUE NOT NULL, twilio_sid TEXT DEFAULT '', twilio_token TEXT DEFAULT '', twilio_phone TEXT DEFAULT '', sendivo_key TEXT DEFAULT '', sendivo_base TEXT DEFAULT '', sms_webhook_url TEXT DEFAULT '', auto_reply TEXT DEFAULT '', auto_reply_enabled INTEGER DEFAULT 0, ai_provider TEXT DEFAULT '', ai_key TEXT DEFAULT '', ai_model TEXT DEFAULT '', ai_prompt TEXT DEFAULT '', ai_enabled INTEGER DEFAULT 0, active INTEGER DEFAULT 1, created_at TEXT NOT NULL);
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
CREATE TABLE IF NOT EXISTS smart_lists (id TEXT PRIMARY KEY, account_id INTEGER NOT NULL, name TEXT NOT NULL, filters TEXT DEFAULT '{}', contact_count INTEGER DEFAULT 0, created_at TEXT NOT NULL, FOREIGN KEY(account_id) REFERENCES accounts(id));
CREATE TABLE IF NOT EXISTS templates (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL, name TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL, FOREIGN KEY(account_id) REFERENCES accounts(id));
CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY AUTOINCREMENT, contact_id INTEGER NOT NULL, account_id INTEGER NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL, FOREIGN KEY(contact_id) REFERENCES contacts(id), FOREIGN KEY(account_id) REFERENCES accounts(id));
CREATE TABLE IF NOT EXISTS tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, contact_id INTEGER NOT NULL, account_id INTEGER NOT NULL, title TEXT NOT NULL, due_at TEXT DEFAULT '', done INTEGER DEFAULT 0, created_at TEXT NOT NULL, FOREIGN KEY(contact_id) REFERENCES contacts(id), FOREIGN KEY(account_id) REFERENCES accounts(id));
CREATE TABLE IF NOT EXISTS activity_log (id INTEGER PRIMARY KEY AUTOINCREMENT, contact_id INTEGER NOT NULL, account_id INTEGER NOT NULL, type TEXT NOT NULL, detail TEXT DEFAULT '', created_at TEXT NOT NULL, FOREIGN KEY(contact_id) REFERENCES contacts(id), FOREIGN KEY(account_id) REFERENCES accounts(id));
CREATE TABLE IF NOT EXISTS blocked_numbers (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL, phone TEXT NOT NULL, reason TEXT DEFAULT 'STOP', created_at TEXT NOT NULL, FOREIGN KEY(account_id) REFERENCES accounts(id));
CREATE TABLE IF NOT EXISTS custom_field_defs (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL, field_key TEXT NOT NULL, label TEXT NOT NULL, field_type TEXT DEFAULT 'text', options TEXT DEFAULT '[]', position INTEGER DEFAULT 0, created_at TEXT NOT NULL, UNIQUE(account_id, field_key), FOREIGN KEY(account_id) REFERENCES accounts(id));
CREATE TABLE IF NOT EXISTS pipelines (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL, name TEXT NOT NULL, position INTEGER DEFAULT 0, created_at TEXT NOT NULL, FOREIGN KEY(account_id) REFERENCES accounts(id));
CREATE TABLE IF NOT EXISTS pipeline_stages (id INTEGER PRIMARY KEY AUTOINCREMENT, pipeline_id INTEGER NOT NULL, account_id INTEGER NOT NULL, name TEXT NOT NULL, position INTEGER DEFAULT 0, created_at TEXT NOT NULL, FOREIGN KEY(pipeline_id) REFERENCES pipelines(id));
CREATE TABLE IF NOT EXISTS opportunities (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL, pipeline_id INTEGER NOT NULL, stage_id INTEGER NOT NULL, contact_id INTEGER NOT NULL, name TEXT NOT NULL, value REAL DEFAULT 0, status TEXT DEFAULT 'open', source TEXT DEFAULT '', notes TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT DEFAULT '', stage_changed_at TEXT DEFAULT '', FOREIGN KEY(account_id) REFERENCES accounts(id), FOREIGN KEY(pipeline_id) REFERENCES pipelines(id), FOREIGN KEY(stage_id) REFERENCES pipeline_stages(id), FOREIGN KEY(contact_id) REFERENCES contacts(id));
CREATE TABLE IF NOT EXISTS calendars (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL, name TEXT NOT NULL, slug TEXT UNIQUE NOT NULL, description TEXT DEFAULT '', duration INTEGER DEFAULT 30, slot_interval INTEGER DEFAULT 30, buffer_minutes INTEGER DEFAULT 0, min_notice_minutes INTEGER DEFAULT 120, days_ahead INTEGER DEFAULT 30, timezone TEXT DEFAULT '', availability TEXT DEFAULT '{}', confirmation_sms TEXT DEFAULT '', notify_owner INTEGER DEFAULT 1, active INTEGER DEFAULT 1, created_at TEXT NOT NULL, FOREIGN KEY(account_id) REFERENCES accounts(id));
CREATE TABLE IF NOT EXISTS appointments (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL, calendar_id INTEGER NOT NULL, contact_id INTEGER NOT NULL, title TEXT DEFAULT '', start_at TEXT NOT NULL, end_at TEXT NOT NULL, status TEXT DEFAULT 'confirmed', notes TEXT DEFAULT '', source TEXT DEFAULT 'manual', cancel_token TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT DEFAULT '', FOREIGN KEY(account_id) REFERENCES accounts(id), FOREIGN KEY(calendar_id) REFERENCES calendars(id), FOREIGN KEY(contact_id) REFERENCES contacts(id));
CREATE TABLE IF NOT EXISTS bulk_actions (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL, user_email TEXT DEFAULT '', action TEXT NOT NULL, label TEXT DEFAULT '', detail TEXT DEFAULT '', total INTEGER DEFAULT 0, succeeded INTEGER DEFAULT 0, skipped INTEGER DEFAULT 0, status TEXT DEFAULT 'completed', created_at TEXT NOT NULL, FOREIGN KEY(account_id) REFERENCES accounts(id));
CREATE TABLE IF NOT EXISTS google_connections (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL, user_id INTEGER, google_email TEXT DEFAULT '', refresh_token TEXT DEFAULT '', access_token TEXT DEFAULT '', token_expires_at TEXT DEFAULT '', status TEXT DEFAULT 'active', error TEXT DEFAULT '', created_at TEXT NOT NULL, FOREIGN KEY(account_id) REFERENCES accounts(id));
CREATE TABLE IF NOT EXISTS app_config (key TEXT PRIMARY KEY, value TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS sites (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL, name TEXT NOT NULL, slug TEXT UNIQUE NOT NULL, kind TEXT DEFAULT 'website', theme TEXT DEFAULT '{}', settings TEXT DEFAULT '{}', status TEXT DEFAULT 'draft', created_at TEXT NOT NULL, updated_at TEXT NOT NULL, FOREIGN KEY(account_id) REFERENCES accounts(id));
CREATE TABLE IF NOT EXISTS site_pages (id INTEGER PRIMARY KEY AUTOINCREMENT, site_id INTEGER NOT NULL, title TEXT NOT NULL, path TEXT DEFAULT '', position INTEGER DEFAULT 0, blocks TEXT DEFAULT '[]', seo_description TEXT DEFAULT '', views INTEGER DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(site_id, path));
CREATE TABLE IF NOT EXISTS uploads (id TEXT PRIMARY KEY, account_id INTEGER NOT NULL, filename TEXT DEFAULT '', mime TEXT DEFAULT '', size INTEGER DEFAULT 0, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS review_requests (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL, contact_id INTEGER NOT NULL, code TEXT UNIQUE NOT NULL, channel TEXT DEFAULT 'sms', sent_at TEXT NOT NULL, opened_at TEXT DEFAULT '', rating INTEGER DEFAULT 0, feedback TEXT DEFAULT '', rated_at TEXT DEFAULT '', went_to_google INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS ai_usage (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER, kind TEXT DEFAULT '', platform_key INTEGER DEFAULT 0, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS calls (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL, contact_id INTEGER, call_sid TEXT DEFAULT '', from_phone TEXT DEFAULT '', status TEXT DEFAULT '', duration INTEGER DEFAULT 0, texted_back INTEGER DEFAULT 0, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ghl_imports (id TEXT PRIMARY KEY, account_id INTEGER NOT NULL, user_email TEXT DEFAULT '', location_id TEXT DEFAULT '', location_name TEXT DEFAULT '', options TEXT DEFAULT '{}', status TEXT DEFAULT 'running', error TEXT DEFAULT '', progress TEXT DEFAULT '{}', report TEXT DEFAULT '{}', created_at TEXT NOT NULL, finished_at TEXT DEFAULT '', FOREIGN KEY(account_id) REFERENCES accounts(id));
CREATE TABLE IF NOT EXISTS trigger_links (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL, name TEXT NOT NULL, slug TEXT NOT NULL, url TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(account_id, slug), FOREIGN KEY(account_id) REFERENCES accounts(id));
CREATE TABLE IF NOT EXISTS short_links (code TEXT PRIMARY KEY, account_id INTEGER NOT NULL, contact_id INTEGER, link_id INTEGER, campaign_id TEXT, channel TEXT DEFAULT '', url TEXT NOT NULL, clicks INTEGER DEFAULT 0, first_clicked_at TEXT DEFAULT '', created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_short_links_campaign ON short_links(campaign_id);
CREATE TABLE IF NOT EXISTS link_clicks (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL, code TEXT NOT NULL, contact_id INTEGER, link_id INTEGER, campaign_id TEXT, url TEXT DEFAULT '', clicked_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_link_clicks_account ON link_clicks(account_id, clicked_at);
CREATE TABLE IF NOT EXISTS import_jobs (id TEXT PRIMARY KEY, account_id INTEGER NOT NULL, filename TEXT DEFAULT '', delimiter TEXT DEFAULT ',', headers TEXT DEFAULT '[]', total_rows INTEGER DEFAULT 0, status TEXT DEFAULT 'uploaded', options TEXT DEFAULT '{}', processed INTEGER DEFAULT 0, created INTEGER DEFAULT 0, updated INTEGER DEFAULT 0, skipped INTEGER DEFAULT 0, errors TEXT DEFAULT '[]', created_at TEXT NOT NULL, finished_at TEXT DEFAULT '', FOREIGN KEY(account_id) REFERENCES accounts(id));
'''

# Columns added after the first release. ensure_columns() adds any that are missing,
# so existing databases upgrade in place without losing data.
MIGRATION_COLUMNS = {
    'accounts': {
        'parent_account_id': 'INTEGER DEFAULT NULL',
        'business_email': "TEXT DEFAULT ''",
        'business_phone': "TEXT DEFAULT ''",
        'business_address': "TEXT DEFAULT ''",
        'business_website': "TEXT DEFAULT ''",
        'timezone': "TEXT DEFAULT 'America/New_York'",
        'sms_provider': "TEXT DEFAULT ''", 'sendivo_from': "TEXT DEFAULT ''",
        'sendivo_webhook_secret': "TEXT DEFAULT ''", 'sendivo_reply_tags': 'INTEGER DEFAULT 1', 'sendivo_optout_sync': 'INTEGER DEFAULT 1',
        'email_provider': "TEXT DEFAULT ''", 'email_preset': "TEXT DEFAULT ''", 'smtp_host': "TEXT DEFAULT ''", 'smtp_port': 'INTEGER DEFAULT 587',
        'smtp_security': "TEXT DEFAULT 'starttls'", 'smtp_user': "TEXT DEFAULT ''", 'smtp_pass': "TEXT DEFAULT ''",
        'email_from_name': "TEXT DEFAULT ''", 'email_from_address': "TEXT DEFAULT ''", 'email_daily_limit': 'INTEGER DEFAULT 0',
        'imap_enabled': 'INTEGER DEFAULT 0', 'imap_host': "TEXT DEFAULT ''", 'imap_port': 'INTEGER DEFAULT 993', 'imap_user': "TEXT DEFAULT ''",
        'quiet_hours_enabled': 'INTEGER DEFAULT 0', 'quiet_start': "TEXT DEFAULT '09:00'", 'quiet_end': "TEXT DEFAULT '20:00'", 'quiet_days': "TEXT DEFAULT '0123456'",
        'track_email_clicks': 'INTEGER DEFAULT 1',
        'review_link': "TEXT DEFAULT ''", 'review_message': "TEXT DEFAULT ''", 'review_threshold': 'INTEGER DEFAULT 4',
        'missed_call_enabled': 'INTEGER DEFAULT 0', 'missed_call_forward': "TEXT DEFAULT ''", 'missed_call_message': "TEXT DEFAULT ''",
        'widget_key': "TEXT DEFAULT ''", 'chat_widget_enabled': 'INTEGER DEFAULT 1', 'chat_widget_color': "TEXT DEFAULT ''", 'chat_widget_greeting': "TEXT DEFAULT ''", 'chat_widget_reply': "TEXT DEFAULT ''",
        'imap_pass': "TEXT DEFAULT ''", 'imap_last_uid': 'INTEGER DEFAULT 0', 'imap_uidvalidity': "TEXT DEFAULT ''", 'imap_status': "TEXT DEFAULT ''",
    },
    'users': {'last_login_at': "TEXT DEFAULT ''"},
    'login_codes': {'attempts': 'INTEGER DEFAULT 0'},
    'contacts': {
        'first_name': "TEXT DEFAULT ''", 'last_name': "TEXT DEFAULT ''", 'company_name': "TEXT DEFAULT ''",
        'address1': "TEXT DEFAULT ''", 'city': "TEXT DEFAULT ''", 'state': "TEXT DEFAULT ''",
        'postal_code': "TEXT DEFAULT ''", 'country': "TEXT DEFAULT ''", 'website': "TEXT DEFAULT ''",
        'date_of_birth': "TEXT DEFAULT ''", 'timezone': "TEXT DEFAULT ''",
        'updated_at': "TEXT DEFAULT ''", 'last_activity_at': "TEXT DEFAULT ''", 'email_dnd': 'INTEGER DEFAULT 0', 'external_id': "TEXT DEFAULT ''",
    },
    'campaigns': {
        'scheduled_at': "TEXT DEFAULT ''", 'started_at': "TEXT DEFAULT ''", 'completed_at': "TEXT DEFAULT ''",
        'next_batch_at': "TEXT DEFAULT ''", 'failed_count': 'INTEGER DEFAULT 0', 'total_count': 'INTEGER DEFAULT 0',
        'channel': "TEXT DEFAULT 'sms'", 'subject': "TEXT DEFAULT ''",
    },
    'campaign_contacts': {'error': "TEXT DEFAULT ''", 'message_id': 'INTEGER DEFAULT NULL'},
    'workflow_enrollments': {'next_run_at': "TEXT DEFAULT ''"},
    'messages': {'status': "TEXT DEFAULT ''", 'error': "TEXT DEFAULT ''", 'channel': "TEXT DEFAULT 'sms'", 'subject': "TEXT DEFAULT ''", 'opened_at': "TEXT DEFAULT ''",
                 'provider_id': "TEXT DEFAULT ''", 'reply_class': "TEXT DEFAULT ''", 'media': "TEXT DEFAULT ''"},
    'templates': {'updated_at': "TEXT DEFAULT ''"},
    'opportunities': {'external_id': "TEXT DEFAULT ''"},
    'calendars': {'google_connection_id': 'INTEGER DEFAULT NULL', 'google_calendar_id': "TEXT DEFAULT ''", 'google_check_busy': 'INTEGER DEFAULT 1'},
    'appointments': {'google_event_id': "TEXT DEFAULT ''", 'google_sync_error': "TEXT DEFAULT ''"},
}

INDEXES = '''
CREATE INDEX IF NOT EXISTS idx_contacts_account ON contacts(account_id);
CREATE INDEX IF NOT EXISTS idx_contacts_phone ON contacts(phone);
CREATE INDEX IF NOT EXISTS idx_contacts_acct_phone ON contacts(account_id, phone);
CREATE INDEX IF NOT EXISTS idx_contacts_acct_email ON contacts(account_id, email);
CREATE INDEX IF NOT EXISTS idx_contacts_acct_created ON contacts(account_id, created_at);
CREATE INDEX IF NOT EXISTS idx_conversations_account ON conversations(account_id);
CREATE INDEX IF NOT EXISTS idx_conversations_contact ON conversations(contact_id);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, sent_at);
CREATE INDEX IF NOT EXISTS idx_forms_key ON forms(form_key);
CREATE INDEX IF NOT EXISTS idx_accounts_key ON accounts(api_key);
CREATE INDEX IF NOT EXISTS idx_users_email ON users(email);
CREATE INDEX IF NOT EXISTS idx_login_codes ON login_codes(email, code, used);
CREATE INDEX IF NOT EXISTS idx_tags_account ON tags(account_id, name);
CREATE INDEX IF NOT EXISTS idx_contact_tags_tag ON contact_tags(tag_id);
CREATE INDEX IF NOT EXISTS idx_workflows_account ON workflows(account_id);
CREATE INDEX IF NOT EXISTS idx_enrollments_workflow ON workflow_enrollments(workflow_id, status);
CREATE INDEX IF NOT EXISTS idx_enrollments_contact ON workflow_enrollments(contact_id);
CREATE INDEX IF NOT EXISTS idx_campaign_contacts ON campaign_contacts(campaign_id, status);
CREATE INDEX IF NOT EXISTS idx_bulk_actions_account ON bulk_actions(account_id, created_at);
CREATE INDEX IF NOT EXISTS idx_google_conn_account ON google_connections(account_id);
CREATE INDEX IF NOT EXISTS idx_campaign_contacts_contact ON campaign_contacts(contact_id);
CREATE INDEX IF NOT EXISTS idx_smart_lists ON smart_lists(account_id);
CREATE INDEX IF NOT EXISTS idx_templates ON templates(account_id);
CREATE INDEX IF NOT EXISTS idx_notes ON notes(contact_id);
CREATE INDEX IF NOT EXISTS idx_tasks ON tasks(contact_id, done);
CREATE INDEX IF NOT EXISTS idx_activity ON activity_log(contact_id, created_at);
CREATE INDEX IF NOT EXISTS idx_blocked ON blocked_numbers(account_id, phone);
CREATE INDEX IF NOT EXISTS idx_cf_defs ON custom_field_defs(account_id);
CREATE INDEX IF NOT EXISTS idx_pipelines ON pipelines(account_id);
CREATE INDEX IF NOT EXISTS idx_stages ON pipeline_stages(pipeline_id, position);
CREATE INDEX IF NOT EXISTS idx_opps_account ON opportunities(account_id, pipeline_id, status);
CREATE INDEX IF NOT EXISTS idx_opps_contact ON opportunities(contact_id);
CREATE INDEX IF NOT EXISTS idx_calendars ON calendars(account_id);
CREATE INDEX IF NOT EXISTS idx_appts_cal ON appointments(calendar_id, start_at);
CREATE INDEX IF NOT EXISTS idx_appts_contact ON appointments(contact_id, start_at);
CREATE INDEX IF NOT EXISTS idx_appts_account ON appointments(account_id, start_at);
CREATE INDEX IF NOT EXISTS idx_contacts_external ON contacts(account_id, external_id);
CREATE INDEX IF NOT EXISTS idx_opps_external ON opportunities(account_id, external_id);
CREATE INDEX IF NOT EXISTS idx_ghl_imports ON ghl_imports(account_id, created_at);
'''


def ensure_columns(c):
    for table, cols in MIGRATION_COLUMNS.items():
        existing = {r[1] for r in c.execute(f'PRAGMA table_info({table})')}
        for col, ddl in cols.items():
            if col not in existing:
                c.execute(f'ALTER TABLE {table} ADD COLUMN {col} {ddl}')


def init_db():
    c = db()
    c.execute('PRAGMA journal_mode=WAL')
    c.executescript(SCHEMA)
    ensure_columns(c)
    c.executescript(INDEXES)
    version = c.execute('PRAGMA user_version').fetchone()[0]
    if version < 2:
        # Split legacy full names into first/last.
        for r in c.execute("SELECT id, name FROM contacts WHERE COALESCE(first_name,'')='' AND COALESCE(last_name,'')='' AND COALESCE(name,'')!=''").fetchall():
            parts = r['name'].strip().split(None, 1)
            c.execute('UPDATE contacts SET first_name=?, last_name=? WHERE id=?', (parts[0], parts[1] if len(parts) > 1 else '', r['id']))
        # Move legacy comma-separated tags into the tags tables.
        for r in c.execute("SELECT id, account_id, tags FROM contacts WHERE COALESCE(tags,'')!=''").fetchall():
            for name in split_tags(r['tags']):
                tag_id = get_or_create_tag(c, r['account_id'], name)
                c.execute('INSERT OR IGNORE INTO contact_tags(contact_id, tag_id) VALUES (?, ?)', (r['id'], tag_id))
        c.execute("UPDATE contacts SET custom_fields='{}' WHERE custom_fields IS NULL OR custom_fields='' OR json_valid(custom_fields)=0")
        c.execute("UPDATE contacts SET updated_at=created_at WHERE COALESCE(updated_at,'')=''")
        # Legacy schedule format "scheduled:<iso>".
        for r in c.execute("SELECT id, status FROM campaigns WHERE status LIKE 'scheduled:%'").fetchall():
            dt = parse_iso(r['status'].split(':', 1)[1])
            c.execute("UPDATE campaigns SET status='scheduled', scheduled_at=? WHERE id=?", (to_iso(dt) if dt else now_iso(), r['id']))
        c.execute("UPDATE campaigns SET status='completed' WHERE status='sent'")
        c.execute('PRAGMA user_version=2')
    # Recipients that were mid-send when the process stopped: never resend (could double-text).
    c.execute("UPDATE campaign_contacts SET status='failed', error='Interrupted by restart' WHERE status='processing'")
    c.execute("UPDATE import_jobs SET status='failed', finished_at=? WHERE status='running'", (now_iso(),))
    c.execute("UPDATE ghl_imports SET status='failed', error='Interrupted by a restart — run it again; nothing gets duplicated', finished_at=? WHERE status='running'", (now_iso(),))
    c.commit()
    c.close()

# --- Generic helpers ---


def normalize_phone(p):
    s = str(p or '').strip()
    if not s:
        return ''
    if re.fullmatch(r'[\d\s().+-]+\.0', s):  # Excel numeric export: 5551234567.0
        s = s[:-2]
    plus = s.startswith('+')
    d = re.sub(r'\D', '', s)
    if not d:
        return ''
    if d.startswith('00') and not plus:
        d = d[2:]
        plus = True
    if plus:
        return '+' + d if 8 <= len(d) <= 15 else ''
    if len(d) == 10:
        return '+1' + d
    if len(d) == 11 and d.startswith('1'):
        return '+' + d
    return ''


EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
CF_KEY_RE = re.compile(r'^[a-z][a-z0-9_]{0,49}$')
TRUE_WORDS = ('1', 'true', 'yes', 'on', 'y', 'x')


def split_tags(v):
    if isinstance(v, (list, tuple)):
        items = v
    else:
        items = re.split(r'[,;|]', str(v or ''))
    out, seen = [], set()
    for t in items:
        t = str(t).strip()
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t[:100])
    return out


def jloads(s, default):
    try:
        v = json.loads(s) if s else default
        return v if isinstance(v, type(default)) else default
    except Exception:
        return default


def req_json():
    d = request.get_json(silent=True)
    return d if isinstance(d, dict) else {}


def err(msg, code=400):
    return jsonify({'error': msg}), code


def generate_code():
    return ''.join(str(secrets.randbelow(10)) for _ in range(6))


def log_activity(c, contact_id, account_id, type_, detail=''):
    c.execute('INSERT INTO activity_log(contact_id, account_id, type, detail, created_at) VALUES (?, ?, ?, ?, ?)',
              (contact_id, account_id, type_, str(detail)[:500], now_iso()))

# --- Contact fields ---

STD_FIELDS = [
    ('first_name', 'First Name', 'text'),
    ('last_name', 'Last Name', 'text'),
    ('name', 'Full Name', 'text'),
    ('phone', 'Phone', 'phone'),
    ('email', 'Email', 'email'),
    ('company_name', 'Company Name', 'text'),
    ('address1', 'Street Address', 'text'),
    ('city', 'City', 'text'),
    ('state', 'State', 'text'),
    ('postal_code', 'Postal Code', 'text'),
    ('country', 'Country', 'text'),
    ('website', 'Website', 'url'),
    ('date_of_birth', 'Date of Birth', 'date'),
    ('timezone', 'Timezone', 'text'),
    ('source', 'Source', 'text'),
]
STD_KEYS = [k for k, _, _ in STD_FIELDS]
STD_LABELS = {k: l for k, l, _ in STD_FIELDS}
SYSTEM_DATE_FIELDS = {'created_at': 'Date Created', 'updated_at': 'Date Updated', 'last_activity_at': 'Last Activity'}
RESERVED_CF_KEYS = set(STD_KEYS) | set(SYSTEM_DATE_FIELDS) | {'id', 'full_name', 'full_address', 'tags', 'dnd', 'notes', 'custom_fields', 'account_id', 'replied'}
CF_TYPES = ['text', 'textarea', 'number', 'date', 'dropdown', 'checkbox', 'phone', 'email', 'url']


def contact_columns(d, existing=None, strict=True):
    """Validate/normalize standard fields from payload d. Returns (updates, warnings).

    strict=True raises ValueError for an invalid phone/email; otherwise the bad value is dropped
    and a warning is returned (CSV import, forms, workflows).
    """
    upd, warnings = {}, []
    for k in STD_KEYS:
        if k not in d or d[k] is None:
            continue
        v = str(d[k]).strip()
        if k == 'phone' and v:
            p = normalize_phone(v)
            if not p:
                if strict:
                    raise ValueError(f'Invalid phone number: {v}')
                warnings.append(f'invalid phone "{v}"')
                continue
            v = p
        elif k == 'email' and v:
            v = v.lower()
            if not EMAIL_RE.match(v):
                if strict:
                    raise ValueError(f'Invalid email: {v}')
                warnings.append(f'invalid email "{v}"')
                continue
        elif k == 'date_of_birth':
            v = normalize_date(v)
        elif k == 'state' and len(v) == 2:
            v = v.upper()
        upd[k] = v[:500]
    ex = dict(existing) if existing is not None else {}
    if ('first_name' in upd or 'last_name' in upd) and 'name' not in upd:
        first = upd.get('first_name', ex.get('first_name') or '')
        last = upd.get('last_name', ex.get('last_name') or '')
        upd['name'] = f'{first} {last}'.strip()
    elif 'name' in upd and 'first_name' not in upd and 'last_name' not in upd:
        parts = upd['name'].split(None, 1)
        upd['first_name'] = parts[0] if parts else ''
        upd['last_name'] = parts[1] if len(parts) > 1 else ''
    return upd, warnings


def get_cf_defs(c, account_id):
    return c.execute('SELECT * FROM custom_field_defs WHERE account_id=? ORDER BY position, id', (account_id,)).fetchall()


def clean_custom_values(c, account_id, values):
    if not isinstance(values, dict):
        return {}
    defs = {r['field_key']: r for r in get_cf_defs(c, account_id)}
    out = {}
    for k, v in values.items():
        k = str(k).strip().lower()
        if k not in defs:
            continue
        t = defs[k]['field_type']
        if t == 'checkbox':
            v = 1 if str(v).strip().lower() in TRUE_WORDS else 0
        elif t == 'number':
            s = str(v if v is not None else '').strip().replace(',', '').replace('$', '')
            if s == '':
                v = ''
            else:
                try:
                    f = float(s)
                    v = int(f) if f.is_integer() else f
                except ValueError:
                    v = str(v).strip()
        elif t == 'date':
            v = normalize_date(v)
        else:
            v = '' if v is None else str(v).strip()[:5000]
        out[k] = v
    return out


def get_or_create_tag(c, account_id, name):
    name = str(name).strip()[:100]
    row = c.execute('SELECT id FROM tags WHERE account_id=? AND lower(name)=lower(?) ORDER BY id LIMIT 1', (account_id, name)).fetchone()
    if row:
        return row['id']
    return c.execute('INSERT INTO tags(account_id, name, created_at) VALUES (?, ?, ?)', (account_id, name, now_iso())).lastrowid


def sync_tag_text(c, account_id, contact_ids=None):
    """Keep the legacy contacts.tags text column in sync with contact_tags."""
    sql = ("UPDATE contacts SET tags=COALESCE((SELECT group_concat(name, ', ') FROM (SELECT t.name AS name FROM contact_tags ct "
           "JOIN tags t ON t.id=ct.tag_id WHERE ct.contact_id=contacts.id ORDER BY t.name)), '') WHERE account_id=?")
    if contact_ids is None:
        c.execute(sql, (account_id,))
        return
    ids = list(contact_ids)
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        c.execute(sql + f" AND id IN ({','.join('?' * len(chunk))})", [account_id] + chunk)


def add_tags(c, account_id, contact_id, names):
    """Returns the tag names that were newly added (for tag_added triggers)."""
    added = []
    for n in split_tags(names):
        tid = get_or_create_tag(c, account_id, n)
        if c.execute('INSERT OR IGNORE INTO contact_tags(contact_id, tag_id) VALUES (?, ?)', (contact_id, tid)).rowcount:
            added.append(n)
    if added:
        sync_tag_text(c, account_id, [contact_id])
        log_activity(c, contact_id, account_id, 'tag', 'Tag added: ' + ', '.join(added))
    return added


def remove_tags(c, account_id, contact_id, names):
    removed = []
    for n in split_tags(names):
        for t in c.execute('SELECT id, name FROM tags WHERE account_id=? AND lower(name)=lower(?)', (account_id, n)).fetchall():
            if c.execute('DELETE FROM contact_tags WHERE contact_id=? AND tag_id=?', (contact_id, t['id'])).rowcount:
                removed.append(t['name'])
    if removed:
        sync_tag_text(c, account_id, [contact_id])
        log_activity(c, contact_id, account_id, 'tag', 'Tag removed: ' + ', '.join(removed))
    return removed


def contact_tag_map(c, contact_ids):
    out = {cid: [] for cid in contact_ids}
    ids = list(contact_ids)
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        rows = c.execute(f"SELECT ct.contact_id, t.id, t.name, t.color FROM contact_tags ct JOIN tags t ON t.id=ct.tag_id WHERE ct.contact_id IN ({','.join('?' * len(chunk))}) ORDER BY t.name", chunk).fetchall()
        for r in rows:
            out[r['contact_id']].append({'id': r['id'], 'name': r['name'], 'color': r['color']})
    return out


def contact_dict(row, tags=None):
    d = dict(row)
    d['custom_fields'] = jloads(d.get('custom_fields'), {})
    if tags is not None:
        d['tag_list'] = tags
    return d


def delete_contacts(c, account_id, ids):
    ids = [int(i) for i in ids]
    deleted = 0
    for i in range(0, len(ids), 400):
        chunk = ids[i:i + 400]
        own = [r['id'] for r in c.execute(f"SELECT id FROM contacts WHERE account_id=? AND id IN ({','.join('?' * len(chunk))})", [account_id] + chunk)]
        if not own:
            continue
        ph = ','.join('?' * len(own))
        c.execute(f'DELETE FROM contact_tags WHERE contact_id IN ({ph})', own)
        c.execute(f'DELETE FROM opportunities WHERE contact_id IN ({ph})', own)
        c.execute(f'DELETE FROM appointments WHERE contact_id IN ({ph})', own)
        c.execute(f'DELETE FROM notes WHERE contact_id IN ({ph})', own)
        c.execute(f'DELETE FROM tasks WHERE contact_id IN ({ph})', own)
        c.execute(f'DELETE FROM activity_log WHERE contact_id IN ({ph})', own)
        c.execute(f'DELETE FROM campaign_contacts WHERE contact_id IN ({ph})', own)
        c.execute(f'DELETE FROM workflow_logs WHERE enrollment_id IN (SELECT id FROM workflow_enrollments WHERE contact_id IN ({ph}))', own)
        c.execute(f'DELETE FROM workflow_enrollments WHERE contact_id IN ({ph})', own)
        c.execute(f'DELETE FROM messages WHERE conversation_id IN (SELECT id FROM conversations WHERE contact_id IN ({ph}))', own)
        c.execute(f'DELETE FROM conversations WHERE contact_id IN ({ph})', own)
        deleted += c.execute(f'DELETE FROM contacts WHERE id IN ({ph})', own).rowcount
    return deleted


def find_duplicate(c, account_id, phone, email):
    if phone:
        r = c.execute('SELECT * FROM contacts WHERE account_id=? AND phone=? ORDER BY id LIMIT 1', (account_id, phone)).fetchone()
        if r:
            return r
    if email:
        r = c.execute('SELECT * FROM contacts WHERE account_id=? AND email=? ORDER BY id LIMIT 1', (account_id, email.lower())).fetchone()
        if r:
            return r
    return None


def insert_contact(c, account_id, cols, custom=None):
    cols = dict(cols)
    if not cols.get('source'):
        cols['source'] = 'manual'
    now = now_iso()
    cols['custom_fields'] = json.dumps(custom or {})
    cols['account_id'] = account_id
    cols['created_at'] = now
    cols['updated_at'] = now
    keys = list(cols)
    return c.execute(f"INSERT INTO contacts({','.join(keys)}) VALUES ({','.join('?' * len(keys))})", [cols[k] for k in keys]).lastrowid


def update_contact_row(c, contact, cols, custom=None, only_fill=False):
    """Update a contact. only_fill=True never overwrites with blanks (imports/forms)."""
    sets, vals = [], []
    for k, v in cols.items():
        if only_fill and v == '':
            continue
        sets.append(f'{k}=?')
        vals.append(v)
    if custom:
        merged = jloads(contact['custom_fields'], {})
        changed = False
        for k, v in custom.items():
            if only_fill and v == '':
                continue
            merged[k] = v
            changed = True
        if changed:
            sets.append('custom_fields=?')
            vals.append(json.dumps(merged))
    if not sets:
        return False
    sets.append('updated_at=?')
    vals.append(now_iso())
    c.execute(f"UPDATE contacts SET {','.join(sets)} WHERE id=?", vals + [contact['id']])
    return True

# --- Contact filter engine (GHL-style smart list filters) ---

FILTER_OPERATORS = {
    'is': 'Is', 'is_not': 'Is not', 'contains': 'Contains', 'not_contains': 'Does not contain',
    'starts_with': 'Starts with', 'ends_with': 'Ends with', 'is_empty': 'Is empty', 'is_not_empty': 'Is not empty',
    'gt': 'Greater than', 'lt': 'Less than', 'before': 'Before (date)', 'after': 'After (date)',
    'in_last_days': 'In the last N days', 'more_than_days_ago': 'More than N days ago',
    'has_tag': 'Has tag', 'not_has_tag': "Doesn't have tag",
}
LEGACY_OPS = {'equals': 'is', 'not_equals': 'is_not'}


def _like(v):
    return v.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


def field_sql(field):
    if field in STD_KEYS or field in SYSTEM_DATE_FIELDS:
        return f"COALESCE(contacts.{field},'')"
    if field.startswith('cf.') or field.startswith('contact.'):
        key = field.split('.', 1)[1]
        if key in STD_KEYS or key in SYSTEM_DATE_FIELDS:
            return f"COALESCE(contacts.{key},'')"
        if not CF_KEY_RE.match(key):
            raise ValueError(f'Bad field: {field}')
        return f"COALESCE(CASE WHEN json_valid(contacts.custom_fields) THEN json_extract(contacts.custom_fields, '$.\"{key}\"') END,'')"
    raise ValueError(f'Unknown filter field: {field}')


def compile_condition(cond):
    field = str(cond.get('field', '')).strip()
    op = str(cond.get('operator') or cond.get('op') or 'is').strip()
    op = LEGACY_OPS.get(op, op)
    val = cond.get('value', '')
    val = '' if val is None else str(val).strip()
    if field in ('tags', 'tag'):
        sub = 'EXISTS (SELECT 1 FROM contact_tags ct JOIN tags t ON t.id=ct.tag_id WHERE ct.contact_id=contacts.id AND lower(t.name)=lower(?))'
        if op in ('has_tag', 'is', 'contains'):
            return sub, [val]
        if op in ('not_has_tag', 'is_not', 'not_contains'):
            return 'NOT ' + sub, [val]
        if op == 'is_empty':
            return 'NOT EXISTS (SELECT 1 FROM contact_tags ct WHERE ct.contact_id=contacts.id)', []
        if op == 'is_not_empty':
            return 'EXISTS (SELECT 1 FROM contact_tags ct WHERE ct.contact_id=contacts.id)', []
        raise ValueError(f'Operator "{op}" is not valid for tags')
    if field in ('dnd', 'email_dnd'):
        want = 1 if val.lower() in TRUE_WORDS else 0
        if op == 'is_not':
            want = 1 - want
        return f'COALESCE(contacts.{field},0)=?', [want]
    if field in ('opportunity_stage', 'opportunity_status', 'pipeline'):
        col = {'opportunity_stage': 'stage_id', 'opportunity_status': 'status', 'pipeline': 'pipeline_id'}[field]
        sub = f'EXISTS (SELECT 1 FROM opportunities o WHERE o.contact_id=contacts.id AND o.{col}=?)'
        v = val if col == 'status' else (int(val) if val.isdigit() else -1)
        if op in ('is', 'has_tag', 'contains'):
            return sub, [v]
        if op in ('is_not', 'not_has_tag', 'not_contains'):
            return 'NOT ' + sub, [v]
        raise ValueError(f'Operator "{op}" is not valid for {field}')
    if field == 'has_appointment':
        sub = ("EXISTS (SELECT 1 FROM appointments a WHERE a.contact_id=contacts.id AND a.status!='cancelled' AND a.start_at>=?)")
        want = val.lower() in TRUE_WORDS
        if op == 'is_not':
            want = not want
        return (sub if want else 'NOT ' + sub), [now_iso()]
    if field == 'replied':
        sub = ("EXISTS (SELECT 1 FROM conversations cv JOIN messages m ON m.conversation_id=cv.id "
               "WHERE cv.contact_id=contacts.id AND m.direction='inbound')")
        want = val.lower() in TRUE_WORDS
        if op == 'is_not':
            want = not want
        return (sub if want else 'NOT ' + sub), []
    expr = field_sql(field)
    if field == 'phone' and op in ('is', 'is_not') and normalize_phone(val):
        val = normalize_phone(val)
    if op == 'is':
        return f'lower({expr})=lower(?)', [val]
    if op == 'is_not':
        return f'lower({expr})!=lower(?)', [val]
    if op == 'contains':
        return f"{expr} LIKE ? ESCAPE '\\'", [f'%{_like(val)}%']
    if op == 'not_contains':
        return f"{expr} NOT LIKE ? ESCAPE '\\'", [f'%{_like(val)}%']
    if op == 'starts_with':
        return f"{expr} LIKE ? ESCAPE '\\'", [f'{_like(val)}%']
    if op == 'ends_with':
        return f"{expr} LIKE ? ESCAPE '\\'", [f'%{_like(val)}']
    if op == 'is_empty':
        return f"{expr}=''", []
    if op == 'is_not_empty':
        return f"{expr}!=''", []
    if op in ('gt', 'lt'):
        try:
            num = float(val.replace(',', '').replace('$', ''))
        except ValueError:
            raise ValueError(f'"{val}" is not a number')
        return f"({expr}!='' AND CAST({expr} AS REAL) {'>' if op == 'gt' else '<'} ?)", [num]
    if op in ('before', 'after'):
        d = normalize_date(val)
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', d):
            raise ValueError(f'"{val}" is not a date')
        return f"({expr}!='' AND substr({expr},1,10) {'<' if op == 'before' else '>'} ?)", [d]
    if op in ('in_last_days', 'more_than_days_ago'):
        try:
            n = int(float(val))
        except ValueError:
            raise ValueError(f'"{val}" is not a number of days')
        cutoff = (now_dt() - timedelta(days=n)).date().isoformat()
        return f"({expr}!='' AND substr({expr},1,10) {'>=' if op == 'in_last_days' else '<'} ?)", [cutoff]
    raise ValueError(f'Unknown operator: {op}')


def build_contact_where(account_id, conditions=None, match='all', q=''):
    where, params = ['contacts.account_id=?'], [account_id]
    q = str(q or '').strip()
    if q:
        like = f'%{_like(q)}%'
        parts = ["contacts.name LIKE ? ESCAPE '\\'", "contacts.email LIKE ? ESCAPE '\\'", "contacts.phone LIKE ? ESCAPE '\\'",
                 "contacts.company_name LIKE ? ESCAPE '\\'", "(COALESCE(contacts.first_name,'') || ' ' || COALESCE(contacts.last_name,'')) LIKE ? ESCAPE '\\'"]
        p = [like] * 5
        digits = re.sub(r'\D', '', q)
        if len(digits) >= 3:
            parts.append('contacts.phone LIKE ?')
            p.append(f'%{digits}%')
        where.append('(' + ' OR '.join(parts) + ')')
        params += p
    compiled = []
    for cond in conditions or []:
        if not isinstance(cond, dict) or not cond.get('field'):
            continue
        sql, p = compile_condition(cond)
        compiled.append(sql)
        params += p
    if compiled:
        where.append('(' + (' OR ' if match == 'any' else ' AND ').join(compiled) + ')')
    return ' AND '.join(where), params


def legacy_conditions(src):
    """Translate old ?tag=&source=&dnd= params / smart list format into conditions."""
    conds = []
    if src.get('tag'):
        conds.append({'field': 'tags', 'operator': 'has_tag', 'value': src.get('tag')})
    if src.get('source'):
        conds.append({'field': 'source', 'operator': 'is', 'value': src.get('source')})
    dnd = src.get('dnd')
    if dnd is not None and str(dnd) != '':
        conds.append({'field': 'dnd', 'operator': 'is', 'value': str(dnd)})
    return conds


def parse_filter_spec(src):
    """src: dict-like (request.args or JSON). Returns (conditions, match, q)."""
    raw = src.get('filters')
    if isinstance(raw, str) and raw.strip():
        try:
            raw = json.loads(raw)
        except ValueError:
            raise ValueError('filters must be JSON')
    if isinstance(raw, dict):  # smart-list object form
        conds = list(raw.get('conditions') or []) + legacy_conditions(raw)
        return conds, (raw.get('match') or src.get('match') or 'all'), (raw.get('q') or src.get('q') or '')
    conds = list(raw) if isinstance(raw, list) else []
    return conds + legacy_conditions(src), (src.get('match') or 'all'), (src.get('q') or '')


def resolve_contact_ids(c, account_id, d):
    """Bulk target: explicit contact_ids, or select_all + filter spec."""
    if d.get('select_all'):
        conds, match, q = parse_filter_spec(d)
        where, params = build_contact_where(account_id, conds, match, q)
        return [r[0] for r in c.execute(f'SELECT contacts.id FROM contacts WHERE {where} ORDER BY contacts.id', params)]
    ids = []
    for i in d.get('contact_ids') or []:
        try:
            ids.append(int(i))
        except (TypeError, ValueError):
            pass
    own = []
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        own += [r[0] for r in c.execute(f"SELECT id FROM contacts WHERE account_id=? AND id IN ({','.join('?' * len(chunk))}) ORDER BY id", [account_id] + chunk)]
    return own


def contact_matches(c, account_id, contact_id, conditions, match='all'):
    where, params = build_contact_where(account_id, conditions, match)
    return c.execute(f'SELECT 1 FROM contacts WHERE {where} AND contacts.id=?', params + [contact_id]).fetchone() is not None

# --- Merge fields (GHL-style {{contact.first_name}}) ---

MERGE_RE = re.compile(r'\{\{\s*([a-zA-Z_]\w*)\.(\w+)\s*(?:\|\s*(?:default\s*:\s*)?(?:"([^"]*)"|\'([^\']*)\'|([^}]*?)))?\s*\}\}')
LEGACY_MERGE_RE = re.compile(r'(?<!\{)\{(name|first_name|last_name|full_name|phone|email|company_name|city|state)\}(?!\})')


def account_owner(c, account_id):
    return c.execute('SELECT * FROM users WHERE account_id=? AND active=1 ORDER BY is_admin DESC, id LIMIT 1', (account_id,)).fetchone()


def build_merge_context(c, account, contact=None, user=None):
    ctx = {}
    if contact is not None:
        cd = dict(contact)
        for k in STD_KEYS:
            ctx['contact.' + k] = cd.get(k) or ''
        ctx['contact.id'] = cd.get('id', '')
        ctx['contact.full_name'] = cd.get('name') or f"{cd.get('first_name') or ''} {cd.get('last_name') or ''}".strip()
        ctx['contact.name'] = ctx['contact.full_name']
        state_zip = f"{cd.get('state') or ''} {cd.get('postal_code') or ''}".strip()
        ctx['contact.full_address'] = ', '.join(x for x in [cd.get('address1'), cd.get('city'), state_zip, cd.get('country')] if x)
        ctx['contact.created_at'] = (cd.get('created_at') or '')[:10]
        if cd.get('id'):
            tags = c.execute('SELECT t.name FROM contact_tags ct JOIN tags t ON t.id=ct.tag_id WHERE ct.contact_id=? ORDER BY t.name', (cd['id'],)).fetchall()
            ctx['contact.tags'] = ', '.join(t['name'] for t in tags)
        for k, v in jloads(cd.get('custom_fields'), {}).items():
            ctx['contact.' + str(k).lower()] = '' if v is None else v
    if contact is not None and dict(contact).get('id'):
        cid = dict(contact)['id']
        tzc = tz_for(account) if account is not None else timezone.utc
        appt = c.execute("SELECT a.*, cal.name AS calendar_name, cal.timezone AS cal_tz FROM appointments a JOIN calendars cal ON cal.id=a.calendar_id "
                         "WHERE a.contact_id=? AND a.status!='cancelled' AND a.start_at>=? ORDER BY a.start_at LIMIT 1", (cid, now_iso())).fetchone()
        if appt is None:
            appt = c.execute("SELECT a.*, cal.name AS calendar_name, cal.timezone AS cal_tz FROM appointments a JOIN calendars cal ON cal.id=a.calendar_id "
                             "WHERE a.contact_id=? ORDER BY a.start_at DESC LIMIT 1", (cid,)).fetchone()
        if appt is not None:
            try:
                from zoneinfo import ZoneInfo
                atz = ZoneInfo(appt['cal_tz']) if appt['cal_tz'] else tzc
            except Exception:
                atz = tzc
            st = parse_iso(appt['start_at']).astimezone(atz)
            ctx.update({'appointment.title': appt['title'] or appt['calendar_name'], 'appointment.calendar': appt['calendar_name'],
                        'appointment.start_date': st.strftime('%A, %B %d, %Y').replace(' 0', ' '),
                        'appointment.start_time': st.strftime('%I:%M %p').lstrip('0') + ' ' + (st.tzname() or ''),
                        'appointment.date_time': st.strftime('%a %b %d at %I:%M %p').replace(' 0', ' ') + ' ' + (st.tzname() or ''),
                        'appointment.status': appt['status'],
                        'appointment.cancel_link': f"{BASE_URL or 'http://localhost:5000'}/appointments/{appt['cancel_token']}"})
        opp = c.execute('SELECT o.*, p.name AS pipeline_name, s.name AS stage_name FROM opportunities o JOIN pipelines p ON p.id=o.pipeline_id '
                        'JOIN pipeline_stages s ON s.id=o.stage_id WHERE o.contact_id=? ORDER BY (o.status=\'open\') DESC, o.updated_at DESC LIMIT 1', (cid,)).fetchone()
        if opp is not None:
            ctx.update({'opportunity.name': opp['name'], 'opportunity.value': f"{opp['value']:,.2f}".rstrip('0').rstrip('.') if opp['value'] else '0',
                        'opportunity.stage': opp['stage_name'], 'opportunity.pipeline': opp['pipeline_name'], 'opportunity.status': opp['status'],
                        'opportunity.source': opp['source']})
    if account is not None:
        a = dict(account)
        ctx['location.name'] = a.get('name') or ''
        ctx['location.phone'] = a.get('business_phone') or (a.get('sendivo_from') if a.get('sms_provider') == 'sendivo' else '') or a.get('twilio_phone') or a.get('sendivo_from') or ''
        ctx['location.email'] = a.get('business_email') or ''
        ctx['location.address'] = a.get('business_address') or ''
        ctx['location.full_address'] = a.get('business_address') or ''
        ctx['location.website'] = a.get('business_website') or ''
        ctx['location.timezone'] = a.get('timezone') or ''
        if a.get('id'):
            for r in c.execute('SELECT slug FROM calendars WHERE account_id=? AND active=1', (a['id'],)):
                ctx['calendar.' + r['slug'].replace('-', '_')] = f"{BASE_URL or 'http://localhost:5000'}/book/{r['slug']}"
        if user is None and a.get('id'):
            user = account_owner(c, a['id'])
            if user is None and a.get('parent_account_id'):
                user = account_owner(c, a['parent_account_id'])
    if user is not None:
        u = dict(user)
        uname = (u.get('name') or '').strip() or (u.get('email') or '').split('@')[0]
        parts = uname.split(None, 1)
        ctx['user.name'] = uname
        ctx['user.first_name'] = parts[0] if parts else ''
        ctx['user.last_name'] = parts[1] if len(parts) > 1 else ''
        ctx['user.email'] = u.get('email') or ''
    now = now_dt().astimezone(tz_for(account)) if account is not None else now_dt()
    ctx.update({
        'right_now.date': now.strftime('%Y-%m-%d'),
        'right_now.middle_endian_date': now.strftime('%m/%d/%Y'),
        'right_now.little_endian_date': now.strftime('%d/%m/%Y'),
        'right_now.time': now.strftime('%I:%M %p').lstrip('0'),
        'right_now.day': str(now.day),
        'right_now.day_of_week': now.strftime('%A'),
        'right_now.month': str(now.month),
        'right_now.month_name': now.strftime('%B'),
        'right_now.year': str(now.year),
        'right_now.hour': str(now.hour),
        'right_now.minute': f'{now.minute:02d}',
    })
    try:
        for l in c.execute('SELECT slug FROM trigger_links WHERE account_id=?', (account['id'],)):
            ctx[f"trigger_link.{l['slug']}"] = f"{BASE_URL or 'http://localhost:5000'}/l/abc1234"  # preview only; real sends get a per-contact link
        ctx['review_link'] = f"{BASE_URL or 'http://localhost:5000'}/r/abc12345"
    except Exception:
        pass
    return ctx


def render_merge(text, ctx):
    """{{contact.first_name}}, {{contact.first_name|there}}, {{contact.first_name | default: "there"}}, legacy {first_name}."""
    if not text:
        return ''

    def rep(m):
        val = ctx.get(f'{m.group(1).lower()}.{m.group(2).lower()}')
        if val is None or str(val).strip() == '':
            if m.group(3) is not None:
                return m.group(3)
            if m.group(4) is not None:
                return m.group(4)
            return (m.group(5) or '').strip()
        return str(val)

    out = MERGE_RE.sub(rep, text)

    def legacy(m):
        k = m.group(1)
        v = str(ctx.get('contact.full_name' if k in ('name', 'full_name') else 'contact.' + k) or '').strip()
        if not v and k in ('name', 'full_name', 'first_name'):
            return 'there'
        return v
    return spin(LEGACY_MERGE_RE.sub(legacy, out))


SPIN_RE = re.compile(r'\{([^{}]*\|[^{}]*)\}')


def spin(text):
    """Spintax: {Hi|Hey|Hello} picks one option per message (nested groups resolve inside-out)."""
    if not text or '|' not in text or '{' not in text:
        return text
    for _ in range(20):
        new = SPIN_RE.sub(lambda m: secrets.choice(m.group(1).split('|')), text)
        if new == text:
            break
        text = new
    return text


# --- Trigger links & click tracking ---

URL_RE = re.compile(r'https?://[^\s<>"\')\]]+[^\s<>"\')\].,;:!?]')
TRIGGER_TOKEN_RE = re.compile(r'\{\{\s*trigger_link\.([a-z0-9_-]+)\s*\}\}', re.I)
BOT_UA_RE = re.compile(r'bot|crawl|spider|preview|facebookexternalhit|slack|whatsapp|telegram|discord|skype|curl|wget|python-requests|httpclient|scanner|safelinks|proofpoint|mimecast|barracuda|go-http', re.I)


def new_short_code(c):
    for _ in range(10):
        code = secrets.token_urlsafe(5).replace('-', 'x').replace('_', 'z')[:7]
        if not c.execute('SELECT 1 FROM short_links WHERE code=?', (code,)).fetchone():
            return code
    return secrets.token_hex(6)


def short_url(c, account_id, contact_id, url, link_id=None, campaign_id=None, channel=''):
    code = new_short_code(c)
    c.execute('INSERT INTO short_links(code, account_id, contact_id, link_id, campaign_id, channel, url, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
              (code, account_id, contact_id, link_id, campaign_id, channel, url, now_iso()))
    return f"{BASE_URL or 'http://localhost:5000'}/l/{code}"


def expand_trigger_links(c, account_id, contact_id, text, campaign_id=None, channel='sms'):
    """Replace {{trigger_link.slug}} with a per-contact tracked short link."""
    if not text or 'trigger_link' not in text:
        return text

    def rep(m):
        link = c.execute('SELECT * FROM trigger_links WHERE account_id=? AND slug=?', (account_id, m.group(1).lower())).fetchone()
        return short_url(c, account_id, contact_id, link['url'], link['id'], campaign_id, channel) if link else ''
    return TRIGGER_TOKEN_RE.sub(rep, text)


def track_email_links(c, account_id, contact_id, text, campaign_id=None):
    """Wrap every plain URL in an email body in a tracked redirect (one short link per distinct URL)."""
    base = BASE_URL or 'http://localhost:5000'
    seen = {}

    def rep(m):
        u = m.group(0)
        if u.startswith(base + '/l/') or u.startswith(base + '/u/'):
            return u
        if u not in seen:
            seen[u] = short_url(c, account_id, contact_id, u, None, campaign_id, 'email')
        return seen[u]
    return URL_RE.sub(rep, text)


def link_stats(c, account_id):
    rows = c.execute("""SELECT link_id, COUNT(*) clicks, COUNT(DISTINCT contact_id) contacts FROM link_clicks
                         WHERE account_id=? AND link_id IS NOT NULL GROUP BY link_id""", (account_id,)).fetchall()
    return {r['link_id']: {'clicks': r['clicks'], 'contacts': r['contacts']} for r in rows}


def merge_field_catalog(c, account_id):
    groups = [{'label': 'Contact', 'fields': [{'label': l, 'token': '{{contact.%s}}' % k} for k, l, _ in STD_FIELDS if k != 'name'] + [
        {'label': 'Full Name', 'token': '{{contact.full_name}}'},
        {'label': 'Full Address', 'token': '{{contact.full_address}}'},
        {'label': 'Tags', 'token': '{{contact.tags}}'},
        {'label': 'Contact ID', 'token': '{{contact.id}}'},
    ]}]
    cfs = get_cf_defs(c, account_id)
    if cfs:
        groups.append({'label': 'Custom Fields', 'fields': [{'label': r['label'], 'token': '{{contact.%s}}' % r['field_key']} for r in cfs]})
    groups += [
        {'label': 'Business', 'fields': [
            {'label': 'Business Name', 'token': '{{location.name}}'},
            {'label': 'Business Phone', 'token': '{{location.phone}}'},
            {'label': 'Business Email', 'token': '{{location.email}}'},
            {'label': 'Business Address', 'token': '{{location.full_address}}'},
            {'label': 'Business Website', 'token': '{{location.website}}'},
        ] + [{'label': f"Booking link: {r['name']}", 'token': '{{calendar.%s}}' % r['slug'].replace('-', '_')} for r in c.execute('SELECT name, slug FROM calendars WHERE account_id=? AND active=1', (account_id,))]},
        {'label': 'Appointment (next upcoming)', 'fields': [
            {'label': 'Appointment Date & Time', 'token': '{{appointment.date_time}}'},
            {'label': 'Appointment Date', 'token': '{{appointment.start_date}}'},
            {'label': 'Appointment Time', 'token': '{{appointment.start_time}}'},
            {'label': 'Calendar Name', 'token': '{{appointment.calendar}}'},
            {'label': 'Cancel Link', 'token': '{{appointment.cancel_link}}'},
        ]},
        {'label': 'Opportunity (latest)', 'fields': [
            {'label': 'Opportunity Name', 'token': '{{opportunity.name}}'},
            {'label': 'Opportunity Value', 'token': '{{opportunity.value}}'},
            {'label': 'Stage', 'token': '{{opportunity.stage}}'},
            {'label': 'Pipeline', 'token': '{{opportunity.pipeline}}'},
            {'label': 'Status', 'token': '{{opportunity.status}}'},
        ]},
        {'label': 'User (sender)', 'fields': [
            {'label': 'User Name', 'token': '{{user.name}}'},
            {'label': 'User First Name', 'token': '{{user.first_name}}'},
            {'label': 'User Last Name', 'token': '{{user.last_name}}'},
            {'label': 'User Email', 'token': '{{user.email}}'},
        ]},
        {'label': 'Date / Time', 'fields': [
            {'label': 'Today (YYYY-MM-DD)', 'token': '{{right_now.date}}'},
            {'label': 'Today (MM/DD/YYYY)', 'token': '{{right_now.middle_endian_date}}'},
            {'label': 'Current Time', 'token': '{{right_now.time}}'},
            {'label': 'Day of Week', 'token': '{{right_now.day_of_week}}'},
            {'label': 'Month Name', 'token': '{{right_now.month_name}}'},
            {'label': 'Day of Month', 'token': '{{right_now.day}}'},
            {'label': 'Year', 'token': '{{right_now.year}}'},
        ]},
    ]
    links = c.execute('SELECT name, slug FROM trigger_links WHERE account_id=? ORDER BY name', (account_id,)).fetchall()
    if links:
        groups.append({'label': 'Trigger Links', 'fields': [{'label': l['name'], 'token': '{{trigger_link.%s}}' % l['slug']} for l in links]})
    return groups

# --- Auth ---


def accessible_account_ids(c, home_id):
    return [home_id] + [r['id'] for r in c.execute('SELECT id FROM accounts WHERE parent_account_id=? AND active=1 ORDER BY id', (home_id,))]


def get_account():
    key = request.headers.get('X-API-Key') or request.args.get('api_key') or ''
    c = db()
    try:
        if key:
            acct = c.execute('SELECT * FROM accounts WHERE api_key=? AND active=1', (key,)).fetchone()
            if acct:
                g.user = None
                g.home_id = acct['id']
            return acct
        uid = session.get('user_id')
        if uid:
            user = c.execute('SELECT * FROM users WHERE id=? AND active=1', (uid,)).fetchone()
            if not user:
                return None
            home_id = user['account_id']
            acct_id = session.get('account_id') or home_id
            if acct_id not in accessible_account_ids(c, home_id):
                acct_id = home_id
                session['account_id'] = home_id
            acct = c.execute('SELECT * FROM accounts WHERE id=? AND active=1', (acct_id,)).fetchone()
            if acct:
                g.user = user
                g.home_id = home_id
            return acct
        legacy = session.get('api_key')  # sessions created before user_id was stored
        if legacy:
            acct = c.execute('SELECT * FROM accounts WHERE api_key=? AND active=1', (legacy,)).fetchone()
            if acct:
                g.user = account_owner(c, acct['id'])
                g.home_id = acct['parent_account_id'] or acct['id']
            return acct
        return None
    finally:
        c.close()


def require_auth(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        acct = get_account()
        if not acct:
            if request.path.startswith('/api/') and request.path != '/api/integrations/google/connect':
                return jsonify({'error': 'Not signed in or invalid API key'}), 401
            return redirect('/login')
        g.account = acct
        return fn(*args, **kwargs)
    return wrapper


def needs_setup():
    c = db()
    count = c.execute('SELECT COUNT(*) FROM accounts WHERE active=1').fetchone()[0]
    c.close()
    return count == 0

# --- SMS providers ---


def _resp_error(r):
    try:
        j = r.json()
        e = j.get('error') if isinstance(j, dict) else None
        if isinstance(e, dict):
            return str(e.get('message') or e.get('code') or e)[:300]
        return str(j.get('message') or e or j)[:300]
    except Exception:
        return f'HTTP {r.status_code}: {r.text[:200]}'


class TwilioSMS:
    def __init__(self, sid, token, from_phone):
        self.sid, self.token, self.from_phone = sid, token, from_phone

    def send(self, to, body):
        r = requests.post(f'https://api.twilio.com/2010-04-01/Accounts/{self.sid}/Messages.json', auth=(self.sid, self.token),
                          data={'To': to, 'From': self.from_phone, 'Body': body}, timeout=30)
        return (True, '') if r.ok else (False, _resp_error(r))


SENDIVO_BASE = 'https://app.sendivo.io/api/v1'


def _sendivo_http(method, url, **kw):
    """Single HTTP entry point for Sendivo (patched in tests)."""
    kw.setdefault('timeout', 30)
    return requests.request(method, url, **kw)


class SendivoSMS:
    """Sendivo REST API: POST /sms {to, message, from?} with `Authorization: Bearer sdk_…`."""
    def __init__(self, key, base_url='', from_phone=''):
        self.key = key
        self.base_url = (base_url or SENDIVO_BASE).rstrip('/')
        self.from_phone = from_phone

    def send(self, to, body):
        payload = {'to': to, 'message': body}
        if self.from_phone:
            payload['from'] = self.from_phone
        r = _sendivo_http('POST', f'{self.base_url}/sms', headers={'Authorization': f'Bearer {self.key}', 'Accept': 'application/json'}, json=payload)
        try:
            j = r.json()
        except Exception:
            j = {}
        if r.ok and not (isinstance(j, dict) and j.get('success') is False):
            data = j.get('data') if isinstance(j, dict) else None
            self.last_id = str((data or {}).get('message_id') or '') if isinstance(data, dict) else ''
            return True, ''
        return False, _resp_error(r)

    def api(self, method, path, **kw):
        """Authenticated call to any Sendivo endpoint. Returns (ok, data|error message)."""
        r = _sendivo_http(method, f'{self.base_url}{path}', headers={'Authorization': f'Bearer {self.key}', 'Accept': 'application/json'}, **kw)
        try:
            j = r.json()
        except Exception:
            j = {}
        if not r.ok or (isinstance(j, dict) and j.get('success') is False):
            return False, _resp_error(r)
        return True, (j.get('data') if isinstance(j, dict) and 'data' in j else j)


SENDIVO_REPLY_CLASSES = {'positive': 'Positive reply', 'negative': 'Negative reply', 'optout': 'Opt-out reply', 'wrong_contact': 'Wrong contact',
                         'question': 'Question', 'auto_reply': 'Auto-reply', 'unknown': 'Unclassified'}
SENDIVO_CLASS_ALIASES = {'interested': 'positive', 'not_interested': 'negative', 'opt_out': 'optout', 'opted_out': 'optout', 'stop': 'optout',
                         'wrong_number': 'wrong_contact', 'wrong_person': 'wrong_contact', 'autoreply': 'auto_reply', 'unclassified': 'unknown'}


def norm_reply_class(v):
    v = re.sub(r'[^a-z_]', '', str(v or '').strip().lower().replace('-', '_').replace(' ', '_'))
    v = SENDIVO_CLASS_ALIASES.get(v, v)
    return v if v in SENDIVO_REPLY_CLASSES else ''


def sendivo_for(account):
    if not _acct(account, 'sendivo_key'):
        return None
    return SendivoSMS(account['sendivo_key'], _acct(account, 'sendivo_base'), _acct(account, 'sendivo_from'))


def sendivo_optout_async(account_id, phones):
    """Mirror KoldEmail DND to Sendivo (POST /contacts/opt-out) so both systems block the number. Best-effort, background."""
    phones = [p for p in dict.fromkeys(phones) if p]
    if not phones:
        return
    c = db()
    acct = c.execute('SELECT * FROM accounts WHERE id=?', (account_id,)).fetchone()
    c.close()
    if not acct or not acct['sendivo_key'] or not acct['sendivo_optout_sync']:
        return
    sv = sendivo_for(acct)

    def run():
        for p in phones[:5000]:
            try:
                ok, res = sv.api('POST', '/contacts/opt-out', json={'phone_number': p})
                if not ok and 'not found' not in str(res).lower():
                    print(f'[SENDIVO] opt-out sync failed for account {account_id}: {res}', flush=True)
            except Exception as e:
                print(f'[SENDIVO] opt-out sync error for account {account_id}: {e}', flush=True)
    threading.Thread(target=run, daemon=True).start()


def sendivo_numbers(key, base_url=''):
    """Validate a Sendivo key and list its phone numbers. Returns (ok, numbers|error)."""
    r = _sendivo_http('GET', f'{(base_url or SENDIVO_BASE).rstrip("/")}/phone-numbers', headers={'Authorization': f'Bearer {key}', 'Accept': 'application/json'}, timeout=20)
    try:
        j = r.json()
    except Exception:
        j = {}
    if not r.ok or (isinstance(j, dict) and j.get('success') is False):
        return False, _resp_error(r)
    items = j
    for _ in range(3):  # unwrap {data: {...}} / {data: [...]} / {phone_numbers: [...]}
        if isinstance(items, dict):
            items = next((items[k] for k in ('data', 'phone_numbers', 'numbers', 'items', 'results') if k in items), items)
    out = []
    for it in items if isinstance(items, list) else []:
        if isinstance(it, str):
            num, label, active = it, '', True
        elif isinstance(it, dict):
            num = it.get('phone_number') or it.get('number') or it.get('phone') or it.get('e164') or ''
            camp = it.get('campaign') if isinstance(it.get('campaign'), dict) else {}
            label = it.get('friendly_name') or it.get('name') or camp.get('name') or ''
            st = str(it.get('status') or it.get('messaging_status') or '').lower()
            active = st in ('', 'active', 'enabled', 'assigned', 'ready', 'approved')
        else:
            continue
        p = normalize_phone(str(num))
        if p:
            out.append({'phone': p, 'label': str(label or ''), 'active': active})
    return True, out


class WebhookSMS:
    def __init__(self, url):
        self.url = url

    def send(self, to, body):
        r = requests.post(self.url, json={'to': to, 'body': body}, timeout=30)
        return (True, '') if r.ok else (False, _resp_error(r))


def _acct(account, k):
    """Account value or '' when missing/NULL. Keeps 0 as 0 so on/off switches can be turned off."""
    try:
        v = account[k]
    except (IndexError, KeyError):
        return ''
    return '' if v is None else v


def sms_provider_name(account):
    """Which provider sends for this account: the explicit choice if it's configured, else the first configured one."""
    ok = {'twilio': bool(_acct(account, 'twilio_sid') and _acct(account, 'twilio_token') and _acct(account, 'twilio_phone')),
          'sendivo': bool(_acct(account, 'sendivo_key')), 'webhook': bool(_acct(account, 'sms_webhook_url'))}
    choice = _acct(account, 'sms_provider')
    if choice in ok and ok[choice]:
        return choice
    return next((k for k in ('twilio', 'sendivo', 'webhook') if ok[k]), '')


def get_sms_provider(account):
    name = sms_provider_name(account)
    if name == 'twilio':
        return TwilioSMS(account['twilio_sid'], account['twilio_token'], account['twilio_phone'])
    if name == 'sendivo':
        return SendivoSMS(account['sendivo_key'], _acct(account, 'sendivo_base'), _acct(account, 'sendivo_from'))
    if name == 'webhook':
        return WebhookSMS(account['sms_webhook_url'])
    return None


NO_PROVIDER = 'No SMS provider configured (Settings → Phone & SMS)'


def get_or_create_conversation(c, account_id, contact_id):
    row = c.execute('SELECT * FROM conversations WHERE account_id=? AND contact_id=? ORDER BY id LIMIT 1', (account_id, contact_id)).fetchone()
    if row:
        return row
    cid = c.execute('INSERT INTO conversations(account_id, contact_id, last_at) VALUES (?, ?, ?)', (account_id, contact_id, now_iso())).lastrowid
    return c.execute('SELECT * FROM conversations WHERE id=?', (cid,)).fetchone()


def is_blocked(c, account_id, phone):
    return c.execute('SELECT 1 FROM blocked_numbers WHERE account_id=? AND phone=? LIMIT 1', (account_id, phone)).fetchone() is not None


def _hhmm(s, default):
    m = re.fullmatch(r'(\d{1,2}):(\d{2})', str(s or '').strip())
    return (int(m.group(1)), int(m.group(2))) if m and int(m.group(1)) < 24 and int(m.group(2)) < 60 else default


def sms_quiet_resume(account, now=None):
    """None if automated texts may go out now; else the UTC datetime the next allowed window opens.
    Window = quiet_start..quiet_end on allowed days (0=Mon … 6=Sun) in the account's timezone."""
    if not _acct(account, 'quiet_hours_enabled'):
        return None
    from zoneinfo import ZoneInfo
    try:
        tz = ZoneInfo(_acct(account, 'timezone') or 'America/New_York')
    except Exception:
        tz = ZoneInfo('America/New_York')
    days = {int(ch) for ch in str(_acct(account, 'quiet_days') or '0123456') if ch.isdigit() and int(ch) < 7} or set(range(7))
    sh, sm = _hhmm(_acct(account, 'quiet_start'), (9, 0))
    eh, em = _hhmm(_acct(account, 'quiet_end'), (20, 0))
    local = (now or now_dt()).astimezone(tz)
    for add in range(-1, 9):  # yesterday's window may still be open if it crosses midnight
        d = local.date() + timedelta(days=add)
        if d.weekday() not in days:
            continue
        start = datetime(d.year, d.month, d.day, sh, sm, tzinfo=tz)
        end = datetime(d.year, d.month, d.day, eh, em, tzinfo=tz)
        if end <= start:
            end += timedelta(days=1)
        if start <= local < end:
            return None
        if local < start:
            return start.astimezone(timezone.utc)
    return None


def deliver_sms(account, contact_id, body, source='manual', render=True, user=None, campaign_id=None):
    """Render merge fields, enforce DND, send via the account's provider and record the message
    in the contact's conversation. Returns dict(ok, skipped, error, body)."""
    c = db()
    try:
        contact = c.execute('SELECT * FROM contacts WHERE id=? AND account_id=?', (contact_id, account['id'])).fetchone()
        if not contact:
            return {'ok': False, 'skipped': True, 'error': 'Contact not found'}
        if not contact['phone']:
            return {'ok': False, 'skipped': True, 'error': 'Contact has no phone number'}
        if contact['dnd'] or is_blocked(c, account['id'], contact['phone']):
            return {'ok': False, 'skipped': True, 'error': 'Contact is DND / opted out'}
        sms = get_sms_provider(account)
        if sms and body and 'trigger_link' in body:
            body = expand_trigger_links(c, account['id'], contact_id, body, campaign_id, 'sms')
        if sms and body and 'review_link' in body:
            body = expand_review_links(c, account['id'], contact_id, body, 'sms')
        text = render_merge(body, build_merge_context(c, account, contact, user)) if render else (body or '')
        text = text.strip()
        if not text:
            return {'ok': False, 'skipped': True, 'error': 'Message is empty'}
        if not sms:
            return {'ok': False, 'skipped': False, 'error': NO_PROVIDER}
        try:
            ok, error = sms.send(contact['phone'], text)
        except Exception as e:
            ok, error = False, str(e)[:300]
        conv = get_or_create_conversation(c, account['id'], contact_id)
        now = now_iso()
        c.execute('INSERT INTO messages(conversation_id, direction, body, sent_at, status, error, provider_id) VALUES (?, ?, ?, ?, ?, ?, ?)',
                  (conv['id'], 'outbound', text, now, 'sent' if ok else 'failed', '' if ok else error, (getattr(sms, 'last_id', '') or '') if ok else ''))
        c.execute('UPDATE conversations SET last_message=?, last_direction=?, last_at=? WHERE id=?', (text, 'outbound', now, conv['id']))
        c.execute('UPDATE contacts SET last_activity_at=? WHERE id=?', (now, contact_id))
        prefix = f'[{source}] ' if source != 'manual' else ''
        log_activity(c, contact_id, account['id'], 'sms_out' if ok else 'sms_failed', prefix + (text if ok else f'FAILED ({error}): {text}'))
        c.commit()
        return {'ok': ok, 'skipped': False, 'error': error, 'body': text}
    finally:
        c.close()

# --- Email ---


def build_email(to, subject, body, from_addr, from_name=None, reply_to=None, html=None, headers=None):
    if html:
        from email.mime.multipart import MIMEMultipart
        msg = MIMEMultipart('alternative')
        msg.attach(MIMEText(body, 'plain', 'utf-8'))
        msg.attach(MIMEText(html, 'html', 'utf-8'))
    else:
        msg = MIMEText(body, 'plain', 'utf-8')
    for hk, hv in (headers or {}).items():
        msg[hk] = hv
    msg['Subject'] = subject
    msg['From'] = formataddr((from_name, from_addr)) if from_name else from_addr
    msg['To'] = to
    msg['Date'] = formatdate(localtime=False)
    msg['Message-ID'] = make_msgid(domain=from_addr.split('@')[-1] or 'koldemail.com')
    if reply_to:
        msg['Reply-To'] = reply_to
    return msg


def _public_host_ok(host):
    """Block connecting tenant SMTP/IMAP settings to this server's private network (SSRF)."""
    import ipaddress
    import socket
    if os.environ.get('ALLOW_PRIVATE_MAIL_HOSTS') == '1':
        return True
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        raise ValueError(f'Could not find the server "{host}" — check the spelling')
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split('%')[0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            raise ValueError(f'"{host}" points to a private address, which is not allowed')
    return True


def _smtp_http(cfg):
    """Open an authenticated SMTP connection for an account config (patched in tests)."""
    _public_host_ok(cfg['host'])
    port, sec = int(cfg['port'] or 587), cfg.get('security') or 'starttls'
    s = smtplib.SMTP_SSL(cfg['host'], port, timeout=30) if sec == 'ssl' else smtplib.SMTP(cfg['host'], port, timeout=30)
    try:
        s.ehlo()
        if sec == 'starttls':
            s.starttls()
            s.ehlo()
        if cfg.get('user') and cfg.get('password'):
            auths = (s.esmtp_features.get('auth') or '').upper().split()
            if 'PLAIN' in auths:
                s.esmtp_features['auth'] = 'PLAIN'  # one method only: Gmail hangs up on the fallback attempt and hides the real error
            try:
                s.login(cfg['user'], cfg['password'])
            except smtplib.SMTPServerDisconnected:
                raise smtplib.SMTPAuthenticationError(535, b'Server closed the connection during login')
    except Exception:
        try:
            s.close()
        except Exception:
            pass
        raise
    return s


def smtp_error_text(e):
    t = str(e)
    if (isinstance(e, smtplib.SMTPAuthenticationError) or 'Username and Password not accepted' in t or '535' in t[:8]
            or 'AUTHENTICATIONFAILED' in t or 'Invalid credentials' in t or 'LOGIN failed' in t or 'authentication failed' in t.lower()):
        return 'Login rejected — check the username and password. Gmail/Google Workspace/Yahoo need an App Password, not your normal password.'
    if isinstance(e, (TimeoutError,)) or 'timed out' in t.lower():
        return 'Connection timed out — check the server name and port.'
    if isinstance(e, ConnectionRefusedError) or 'refused' in t.lower():
        return 'Connection refused — check the port and security setting (587 = STARTTLS, 465 = SSL).'
    if isinstance(e, smtplib.SMTPRecipientsRefused):
        return 'The recipient address was rejected by your mail server.'
    return t[:300] or e.__class__.__name__


def account_smtp(account):
    """The account's own sending server, or None to use the KoldEmail system server."""
    if _acct(account, 'email_provider') != 'smtp' or not _acct(account, 'smtp_host') or not _acct(account, 'email_from_address'):
        return None
    return {'host': account['smtp_host'], 'port': account['smtp_port'] or 587, 'security': account['smtp_security'] or 'starttls',
            'user': account['smtp_user'], 'password': account['smtp_pass'], 'from_addr': account['email_from_address'],
            'from_name': account['email_from_name'] or account['name']}


def send_email_via(cfg, to, subject, body, html=None, headers=None, reply_to=None):
    """Send through an account's SMTP server. Returns (ok, error, message_id_header)."""
    msg = build_email(to, subject, body, cfg['from_addr'], cfg.get('from_name'), reply_to=reply_to, html=html, headers=headers)
    try:
        s = _smtp_http(cfg)
        try:
            s.send_message(msg)
        finally:
            try:
                s.quit()
            except Exception:
                pass
        return True, '', msg['Message-ID']
    except Exception as e:
        print(f'[EMAIL] Account SMTP send to {to} failed: {e}', flush=True)
        return False, smtp_error_text(e), ''


def emails_sent_today(c, account_id):
    start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    return c.execute("""SELECT COUNT(*) FROM messages m JOIN conversations cv ON cv.id=m.conversation_id
                         WHERE cv.account_id=? AND m.channel='email' AND m.direction='outbound' AND m.status IN ('sent','sending','delivered') AND m.sent_at>=?""",
                     (account_id, start)).fetchone()[0]


def send_email(to, subject, body, reply_to=None, from_name=None, html=None, headers=None):
    host = os.environ.get('SMTP_HOST', '')
    port = int(os.environ.get('SMTP_PORT', 25) or 25)
    user = os.environ.get('SMTP_USER', '')
    password = os.environ.get('SMTP_PASS', '')
    from_addr = os.environ.get('SMTP_FROM', user or 'noreply@koldemail.com')
    if not host:
        print(f'[EMAIL] SMTP_HOST not set. Would send to {to}: {subject}\n{body}', flush=True)
        return True
    msg = build_email(to, subject, body, from_addr, from_name, reply_to=reply_to, html=html, headers=headers)
    try:
        s = smtplib.SMTP_SSL(host, port, timeout=30) if port == 465 else smtplib.SMTP(host, port, timeout=30)
        with s:
            if port != 465 and user and password:
                s.starttls()
            if user and password:
                s.login(user, password)
            s.send_message(msg)
        return True
    except Exception as e:
        print(f'[EMAIL] Failed to send to {to}: {e}', flush=True)
        return False

def sign_token(*parts):
    return hmac.new(app.secret_key.encode(), ':'.join(str(p) for p in parts).encode(), 'sha256').hexdigest()[:24]


def unsubscribe_url(contact_id):
    return f"{BASE_URL or 'http://localhost:5000'}/u/{contact_id}/{sign_token('unsub', contact_id)}"


def deliver_email(account, contact_id, subject, body, source='manual', user=None, render=True, campaign_id=None, extra_headers=None, footer=True):
    """Render, enforce DND/unsubscribe, send with unsubscribe footer + open pixel, record in conversation.
    Returns dict(ok, skipped, error, message_id)."""
    import html as _html
    c = db()
    try:
        contact = c.execute('SELECT * FROM contacts WHERE id=? AND account_id=?', (contact_id, account['id'])).fetchone()
        if not contact:
            return {'ok': False, 'skipped': True, 'error': 'Contact not found'}
        if not contact['email']:
            return {'ok': False, 'skipped': True, 'error': 'Contact has no email'}
        if contact['dnd'] or contact['email_dnd']:
            return {'ok': False, 'skipped': True, 'error': 'Contact is DND / unsubscribed from email'}
        body = expand_trigger_links(c, account['id'], contact_id, body, campaign_id, 'email') if body and 'trigger_link' in body else body
        body = expand_review_links(c, account['id'], contact_id, body, 'email') if body and 'review_link' in body else body
        ctx = build_merge_context(c, account, contact, user) if render else {}
        subj = (render_merge(subject, ctx) if render else subject).strip() or '(no subject)'
        text = (render_merge(body, ctx) if render else body).strip()
        if not text:
            return {'ok': False, 'skipped': True, 'error': 'Email body is empty'}
        cfg = account_smtp(account)
        limit = int(_acct(account, 'email_daily_limit') or 0)
        if cfg and limit and emails_sent_today(c, account['id']) >= limit:
            return {'ok': False, 'skipped': False, 'deferred': True, 'error': f'Daily email limit reached ({limit}/day) — remaining emails send tomorrow'}
        conv = get_or_create_conversation(c, account['id'], contact_id)
        now = now_iso()
        sent_text = text
        if _acct(account, 'track_email_clicks') not in (0, '0'):
            sent_text = track_email_links(c, account['id'], contact_id, sent_text, campaign_id)
        mid = c.execute("INSERT INTO messages(conversation_id, direction, body, sent_at, status, channel, subject) VALUES (?, 'outbound', ?, ?, 'sending', 'email', ?)",
                        (conv['id'], text, now, subj)).lastrowid
        c.commit()
        unsub = unsubscribe_url(contact_id)
        addr = ' · '.join(x for x in [account['name'], account['business_address']] if x)
        footer_txt = f"\n\n--\n{addr}\nUnsubscribe: {unsub}" if footer else ''
        pixel = f"{BASE_URL or 'http://localhost:5000'}/e/o/{mid}/{sign_token('open', mid)}.gif"
        body_html = URL_RE.sub(lambda m: f'<a href="{m.group(0)}">{m.group(0)}</a>', _html.escape(sent_text, quote=False)).replace('\n', '<br>')
        foot_html = (f'<hr style="border:0;border-top:1px solid #ddd;margin:24px 0 8px"><div style="font-size:12px;color:#888">{_html.escape(addr)}<br>'
                     f'<a href="{unsub}" style="color:#888">Unsubscribe</a></div>') if footer else ''
        html_body = f'<div style="font-family:Arial,sans-serif;font-size:15px;line-height:1.5;color:#222">{body_html}{foot_html}<img src="{pixel}" width="1" height="1" alt=""></div>'
        hdrs = {'List-Unsubscribe': f'<{unsub}>', 'List-Unsubscribe-Post': 'List-Unsubscribe=One-Click'}
        hdrs.update(extra_headers or {})
        if cfg:
            ok, err_msg, msgid = send_email_via(cfg, contact['email'], subj, sent_text + footer_txt, html=html_body, headers=hdrs)
        else:
            ok = send_email(contact['email'], subj, sent_text + footer_txt, reply_to=account['business_email'] or None, from_name=account['name'], html=html_body, headers=hdrs)
            err_msg, msgid = ('' if ok else 'SMTP send failed'), ''
        c.execute('UPDATE messages SET status=?, error=?, provider_id=? WHERE id=?', ('sent' if ok else 'failed', err_msg, msgid or '', mid))
        c.execute('UPDATE conversations SET last_message=?, last_direction=?, last_at=? WHERE id=?', (f'✉ {subj}', 'outbound', now, conv['id']))
        c.execute('UPDATE contacts SET last_activity_at=? WHERE id=?', (now, contact_id))
        prefix = f'[{source}] ' if source != 'manual' else ''
        log_activity(c, contact_id, account['id'], 'email_out' if ok else 'email_failed', prefix + subj)
        c.commit()
        return {'ok': ok, 'skipped': False, 'error': err_msg, 'message_id': mid, 'body': text}
    finally:
        c.close()


# --- AI ---


def ai_generate_reply(account, conversation_history, contact_name=''):
    if not account['ai_enabled'] or not account['ai_key']:
        return None
    provider = account['ai_provider'] or 'openai'
    api_key = account['ai_key']
    model = account['ai_model'] or ('claude-3-5-haiku-latest' if provider == 'anthropic' else 'gpt-4o-mini')
    system_prompt = account['ai_prompt'] or 'You are a helpful assistant for a local business. Be friendly, professional, and concise. Answer questions and try to help the customer.'
    if contact_name:
        system_prompt += f"\nThe customer's name is {contact_name}."
    system_prompt += '\nYou are replying by SMS: keep it under 300 characters, plain text, no markdown.'
    msgs = []
    for m in conversation_history:
        role = 'user' if m['direction'] == 'inbound' else 'assistant'
        if msgs and msgs[-1]['role'] == role:
            msgs[-1]['content'] += '\n' + m['body']
        else:
            msgs.append({'role': role, 'content': m['body']})
    while msgs and msgs[0]['role'] != 'user':
        msgs.pop(0)
    if not msgs or msgs[-1]['role'] != 'user':
        return None
    try:
        if provider == 'anthropic':
            r = requests.post('https://api.anthropic.com/v1/messages', headers={'x-api-key': api_key, 'anthropic-version': '2023-06-01'},
                              json={'model': model, 'max_tokens': 300, 'system': system_prompt, 'messages': msgs}, timeout=45)
            if r.ok:
                return r.json()['content'][0]['text'].strip()
        else:
            r = requests.post('https://api.openai.com/v1/chat/completions', headers={'Authorization': f'Bearer {api_key}'},
                              json={'model': model, 'messages': [{'role': 'system', 'content': system_prompt}] + msgs, 'max_tokens': 300}, timeout=45)
            if r.ok:
                return r.json()['choices'][0]['message']['content'].strip()
        print(f'[AI] {provider} error: {_resp_error(r)}', flush=True)
    except Exception as e:
        print(f'[AI] Error: {e}', flush=True)
    return None


def ai_reply_to_contact(account_id, contact_id, source='ai'):
    c = db()
    acct = c.execute('SELECT * FROM accounts WHERE id=?', (account_id,)).fetchone()
    contact = c.execute('SELECT * FROM contacts WHERE id=?', (contact_id,)).fetchone()
    conv = c.execute('SELECT id FROM conversations WHERE account_id=? AND contact_id=?', (account_id, contact_id)).fetchone()
    msgs = c.execute('SELECT * FROM messages WHERE conversation_id=? ORDER BY sent_at DESC, id DESC LIMIT 12', (conv['id'],)).fetchall() if conv else []
    c.close()
    if not acct or not contact or not msgs:
        return {'ok': False, 'error': 'No conversation to reply to'}
    reply = ai_generate_reply(acct, list(reversed(msgs)), contact['first_name'] or contact['name'])
    if not reply:
        return {'ok': False, 'error': 'AI not enabled, no new inbound message, or the AI provider returned an error'}
    return deliver_sms(acct, contact_id, reply, source=source, render=False)

# --- Workflow engine ---

WORKFLOW_TRIGGERS = {
    'contact_created': 'Contact Created',
    'form_submitted': 'Form Submitted',
    'tag_added': 'Contact Tag Added',
    'tag_removed': 'Contact Tag Removed',
    'customer_replied': 'Customer Replied',
    'trigger_link_clicked': 'Trigger Link Clicked',
    'missed_call': 'Missed Call',
    'review_submitted': 'Review Rating Submitted',
    'opportunity_created': 'Opportunity Created',
    'opportunity_stage_changed': 'Pipeline Stage Changed',
    'opportunity_status_changed': 'Opportunity Status Changed (won/lost)',
    'appointment_booked': 'Appointment Booked',
    'appointment_status_changed': 'Appointment Status Changed',
    'email_unsubscribed': 'Email Unsubscribed',
    'manual': 'Manual / Bulk Enrollment only',
}
_enr_lock = threading.Lock()
_enr_busy = set()


def wlog(enrollment_id, step_index, action, status, detail):
    c = db()
    c.execute('INSERT INTO workflow_logs(enrollment_id, step_index, action_type, status, detail, executed_at) VALUES (?, ?, ?, ?, ?, ?)',
              (enrollment_id, step_index, action, status, str(detail)[:500], now_iso()))
    c.commit()
    c.close()


def run_workflow_step(enrollment_id, step_index, step, contact_id, account):
    """Execute one non-wait step. Returns 'done' | 'skipped' | 'error' | 'stop'."""
    action = step.get('action', '')
    cfg = step.get('config') or {}
    status, detail = 'done', ''
    pending_triggers = []
    try:
        if action == 'send_sms':
            r = deliver_sms(account, contact_id, cfg.get('message', ''), source='workflow')
            status = 'done' if r['ok'] else ('skipped' if r.get('skipped') else 'error')
            detail = f"SMS sent: {r.get('body', '')[:150]}" if r['ok'] else r['error']
        elif action == 'send_review_request':
            r = send_review_request(account, contact_id, 'email' if cfg.get('channel') == 'email' else 'sms')
            status = 'done' if r['ok'] else ('skipped' if r.get('skipped') else 'error')
            detail = 'Review request sent' if r['ok'] else r['error']
        elif action == 'ai_reply':
            r = ai_reply_to_contact(account['id'], contact_id, source='workflow-ai')
            status = 'done' if r['ok'] else 'skipped'
            detail = f"AI replied: {r.get('body', '')[:150]}" if r['ok'] else r['error']
        else:
            c = db()
            try:
                contact = c.execute('SELECT * FROM contacts WHERE id=?', (contact_id,)).fetchone()
                ctx = build_merge_context(c, account, contact)
                if action in ('add_tag', 'remove_tag'):
                    names = split_tags(render_merge(cfg.get('tag', ''), ctx))
                    if action == 'add_tag':
                        changed = add_tags(c, account['id'], contact_id, names)
                        pending_triggers = [('tag_added', {'tag': t}) for t in changed]
                    else:
                        changed = remove_tags(c, account['id'], contact_id, names)
                        pending_triggers = [('tag_removed', {'tag': t}) for t in changed]
                    detail = f"{'Added' if action == 'add_tag' else 'Removed'} tag: {', '.join(names)}" + ('' if changed else ' (no change)')
                elif action == 'update_field':
                    field = str(cfg.get('field', '')).strip()
                    value = render_merge(str(cfg.get('value', '')), ctx)
                    key = field.split('.', 1)[1] if field.startswith(('cf.', 'contact.')) else field
                    if key in STD_KEYS:
                        cols, warns = contact_columns({key: value}, contact, strict=False)
                        if warns:
                            raise ValueError('; '.join(warns))
                        update_contact_row(c, contact, cols)
                        detail = f'Updated {STD_LABELS[key]} = {value}'
                    else:
                        custom = clean_custom_values(c, account['id'], {key: value})
                        if not custom:
                            raise ValueError(f'Unknown field: {field}')
                        update_contact_row(c, contact, {}, custom)
                        detail = f'Updated {key} = {value}'
                elif action == 'condition':
                    conds = cfg.get('conditions')
                    if not conds:
                        conds = [{'field': cfg.get('field', ''), 'operator': cfg.get('operator', 'is'), 'value': cfg.get('value', '')}]
                    ok = contact_matches(c, account['id'], contact_id, conds, cfg.get('match', 'all'))
                    detail = 'Condition ' + ('met — continuing' if ok else 'NOT met — workflow ended for this contact')
                    if not ok:
                        status = 'stop'
                elif action == 'set_dnd':
                    v = 1 if str(cfg.get('dnd', 1)).lower() in TRUE_WORDS else 0
                    c.execute('UPDATE contacts SET dnd=?, updated_at=? WHERE id=?', (v, now_iso(), contact_id))
                    log_activity(c, contact_id, account['id'], 'dnd', 'DND ' + ('enabled' if v else 'disabled') + ' by workflow')
                    if v and contact['phone']:
                        sendivo_optout_async(account['id'], [contact['phone']])
                    detail = 'DND ' + ('on' if v else 'off')
                elif action == 'add_note':
                    body = render_merge(cfg.get('body', ''), ctx).strip()
                    if body:
                        c.execute('INSERT INTO notes(contact_id, account_id, body, created_at) VALUES (?, ?, ?, ?)', (contact_id, account['id'], body, now_iso()))
                        log_activity(c, contact_id, account['id'], 'note', body[:200])
                    detail = 'Note added'
                elif action == 'create_task':
                    title = render_merge(cfg.get('title', ''), ctx).strip() or 'Follow up'
                    days = float(cfg.get('due_in_days') or 0)
                    due = (now_dt().astimezone(tz_for(account)) + timedelta(days=days)).strftime('%Y-%m-%dT%H:%M') if days else ''
                    c.execute('INSERT INTO tasks(contact_id, account_id, title, due_at, created_at) VALUES (?, ?, ?, ?, ?)', (contact_id, account['id'], title, due, now_iso()))
                    log_activity(c, contact_id, account['id'], 'task', title)
                    detail = f'Task: {title}'
                elif action in ('send_email', 'internal_notify'):
                    subject = render_merge(cfg.get('subject', ''), ctx)
                    body = render_merge(cfg.get('body', ''), ctx)
                    to = ''
                    if action == 'send_email':
                        c.commit()
                        r = deliver_email(account, contact_id, cfg.get('subject', ''), cfg.get('body', ''), source='workflow')
                        status = 'done' if r['ok'] else ('skipped' if r.get('skipped') else 'error')
                        detail = f'Email sent: {subject}' if r['ok'] else r['error']
                    else:
                        to = render_merge(cfg.get('to', ''), ctx).strip() or ctx.get('user.email', '')
                        if not to:
                            status, detail = 'skipped', 'No recipient email'
                    if action == 'internal_notify' and status == 'done':
                        sent = send_email(to, subject or '(no subject)', body, reply_to=account['business_email'] or None, from_name=account['name'])
                        status = 'done' if sent else 'error'
                        detail = f'Notified {to}' + ('' if sent else ' FAILED')
                elif action == 'opportunity':
                    res = upsert_opportunity_for_contact(c, account['id'], contact_id, cfg.get('pipeline_id'), cfg.get('stage_id'),
                                                         render_merge(str(cfg.get('name', '') or ''), ctx), cfg.get('value'), cfg.get('status') or None, source='workflow')
                    detail = res['detail']
                    pending_triggers = res['triggers']
                elif action == 'webhook':
                    url = str(cfg.get('url', '')).strip()
                    if not re.match(r'^https?://', url):
                        raise ValueError('Webhook URL must start with http:// or https://')
                    payload = contact_dict(contact)
                    payload['contact_id'] = contact_id
                    payload['tags'] = ctx.get('contact.tags', '')
                    payload['account'] = {'id': account['id'], 'name': account['name']}
                    r = requests.post(url, json=payload, timeout=15)
                    status = 'done' if r.ok else 'error'
                    detail = f'Webhook {url} → HTTP {r.status_code}'
                else:
                    status, detail = 'skipped', f'Unknown action {action}'
                c.commit()
            finally:
                c.close()
    except Exception as e:
        status, detail = 'error', str(e)[:300]
    wlog(enrollment_id, step_index, action, status, detail)
    for ttype, data in pending_triggers:
        trigger_workflows(ttype, contact_id, account['id'], data)
    return status


def process_workflow_enrollment(enrollment_id):
    with _enr_lock:
        if enrollment_id in _enr_busy:
            return
        _enr_busy.add(enrollment_id)
    try:
        for _ in range(100):  # safety bound on steps executed per pass
            c = db()
            enr = c.execute("SELECT * FROM workflow_enrollments WHERE id=? AND status='active'", (enrollment_id,)).fetchone()
            if not enr:
                c.close()
                return
            wf = c.execute('SELECT * FROM workflows WHERE id=?', (enr['workflow_id'],)).fetchone()
            contact = c.execute('SELECT id FROM contacts WHERE id=?', (enr['contact_id'],)).fetchone()
            if not wf or not contact:
                c.execute("UPDATE workflow_enrollments SET status='stopped', completed_at=? WHERE id=?", (now_iso(), enrollment_id))
                c.commit()
                c.close()
                return
            if wf['status'] != 'published':
                c.close()
                return  # paused while in draft; resumes when re-published
            account = c.execute('SELECT * FROM accounts WHERE id=?', (wf['account_id'],)).fetchone()
            steps = jloads(wf['steps'], [])
            i = enr['current_step']
            if i >= len(steps):
                c.execute("UPDATE workflow_enrollments SET status='completed', completed_at=? WHERE id=?", (now_iso(), enrollment_id))
                c.commit()
                c.close()
                return
            step = steps[i] if isinstance(steps[i], dict) else {}
            if step.get('action') == 'wait':
                wcfg = step.get('config') or {}
                minutes = float(wcfg.get('minutes') or 0)
                nra = parse_iso(enr['next_run_at'])
                if wcfg.get('mode') == 'before_appointment' and not nra:
                    appt = c.execute("SELECT start_at FROM appointments WHERE contact_id=? AND status!='cancelled' AND start_at>? ORDER BY start_at LIMIT 1",
                                     (enr['contact_id'], now_iso())).fetchone()
                    target = parse_iso(appt['start_at']) - timedelta(minutes=minutes) if appt else None
                    if target and target > now_dt():
                        c.execute('UPDATE workflow_enrollments SET next_run_at=? WHERE id=?', (to_iso(target), enrollment_id))
                        c.commit()
                        c.close()
                        return
                    c.execute("UPDATE workflow_enrollments SET current_step=?, next_run_at='' WHERE id=?", (i + 1, enrollment_id))
                    c.commit()
                    c.close()
                    wlog(enrollment_id, i, 'wait', 'done' if appt else 'skipped', 'Time before appointment already passed — continuing' if appt else 'No upcoming appointment — continuing')
                    continue
                if minutes > 0 and not nra:
                    c.execute('UPDATE workflow_enrollments SET next_run_at=? WHERE id=?', (to_iso(now_dt() + timedelta(minutes=minutes)), enrollment_id))
                    c.commit()
                    c.close()
                    return
                if nra and now_dt() < nra:
                    c.close()
                    return
                c.execute("UPDATE workflow_enrollments SET current_step=?, next_run_at='' WHERE id=?", (i + 1, enrollment_id))
                c.commit()
                c.close()
                wlog(enrollment_id, i, 'wait', 'done', f'Waited until {fmt_minutes(minutes)} before the appointment' if wcfg.get('mode') == 'before_appointment' else f'Waited {fmt_minutes(minutes)}')
                continue
            if step.get('action') == 'send_sms':
                resume = sms_quiet_resume(account)
                if resume:
                    if not enr['next_run_at']:
                        c.execute('UPDATE workflow_enrollments SET next_run_at=? WHERE id=?', (to_iso(resume), enrollment_id))
                        c.commit()
                        c.close()
                        wlog(enrollment_id, i, 'send_sms', 'skipped', f'Quiet hours — this text will send when the window opens ({to_iso(resume)})')
                    else:
                        c.execute('UPDATE workflow_enrollments SET next_run_at=? WHERE id=?', (to_iso(resume), enrollment_id))
                        c.commit()
                        c.close()
                    return
                if enr['next_run_at']:
                    c.execute("UPDATE workflow_enrollments SET next_run_at='' WHERE id=?", (enrollment_id,))
                    c.commit()
            c.close()
            result = run_workflow_step(enrollment_id, i, step, enr['contact_id'], account)
            c = db()
            if result == 'stop':
                c.execute("UPDATE workflow_enrollments SET status='completed', current_step=?, completed_at=? WHERE id=?", (i + 1, now_iso(), enrollment_id))
                c.commit()
                c.close()
                return
            c.execute('UPDATE workflow_enrollments SET current_step=? WHERE id=? AND current_step=?', (i + 1, enrollment_id, i))
            c.commit()
            c.close()
    finally:
        with _enr_lock:
            _enr_busy.discard(enrollment_id)


def fmt_minutes(m):
    m = float(m)
    if m >= 1440 and m % 1440 == 0:
        return f'{int(m // 1440)} day(s)'
    if m >= 60 and m % 60 == 0:
        return f'{int(m // 60)} hour(s)'
    return f'{m:g} minute(s)'


def kick_enrollments(ids):
    if not ids:
        return

    def run():
        for i in ids:
            try:
                process_workflow_enrollment(i)
            except Exception:
                traceback.print_exc()
    threading.Thread(target=run, daemon=True).start()


def enroll_contact(c, wf, contact_id):
    """Insert an enrollment unless the contact is already in the workflow (or, without
    'allow re-entry', has ever been through it). Returns the new enrollment id or None."""
    cfg = jloads(wf['trigger_config'], {})
    q = 'SELECT 1 FROM workflow_enrollments WHERE workflow_id=? AND contact_id=?'
    if cfg.get('allow_reentry'):
        q += " AND status='active'"
    if c.execute(q, (wf['id'], contact_id)).fetchone():
        return None
    return c.execute('INSERT INTO workflow_enrollments(workflow_id, contact_id, enrolled_at) VALUES (?, ?, ?)', (wf['id'], contact_id, now_iso())).lastrowid


def trigger_workflows(trigger_type, contact_id, account_id, trigger_data=None, kick=True):
    trigger_data = trigger_data or {}
    c = db()
    new_ids = []
    try:
        wfs = c.execute("SELECT * FROM workflows WHERE account_id=? AND trigger_type=? AND status='published'", (account_id, trigger_type)).fetchall()
        for wf in wfs:
            cfg = jloads(wf['trigger_config'], {})
            if trigger_type == 'form_submitted' and cfg.get('form_key') and trigger_data.get('form_key') != cfg['form_key']:
                continue
            if trigger_type in ('tag_added', 'tag_removed') and str(cfg.get('tag', '')).strip() and str(trigger_data.get('tag', '')).strip().lower() != str(cfg['tag']).strip().lower():
                continue
            if trigger_type in ('opportunity_created', 'opportunity_stage_changed', 'opportunity_status_changed'):
                if cfg.get('pipeline_id') and str(cfg['pipeline_id']) != str(trigger_data.get('pipeline_id')):
                    continue
                if trigger_type == 'opportunity_stage_changed' and cfg.get('stage_id') and str(cfg['stage_id']) != str(trigger_data.get('stage_id')):
                    continue
                if trigger_type == 'opportunity_status_changed' and cfg.get('status') and cfg['status'] != trigger_data.get('status'):
                    continue
            if trigger_type in ('appointment_booked', 'appointment_status_changed'):
                if cfg.get('calendar_id') and str(cfg['calendar_id']) != str(trigger_data.get('calendar_id')):
                    continue
                if trigger_type == 'appointment_status_changed' and cfg.get('status') and cfg['status'] != trigger_data.get('status'):
                    continue
            if trigger_type == 'customer_replied' and cfg.get('channel') and cfg['channel'] != trigger_data.get('channel', 'sms'):
                continue
            if trigger_type == 'review_submitted' and cfg.get('sentiment') and cfg['sentiment'] != trigger_data.get('sentiment'):
                continue
            if trigger_type == 'trigger_link_clicked' and cfg.get('link_id') and str(cfg['link_id']) != str(trigger_data.get('link_id')):
                continue
            if trigger_type == 'customer_replied' and cfg.get('reply_class') and cfg['reply_class'] != trigger_data.get('reply_class'):
                continue
            if trigger_type == 'customer_replied' and str(cfg.get('keyword', '')).strip():
                if str(cfg['keyword']).strip().lower() not in str(trigger_data.get('body', '')).lower():
                    continue
            eid = enroll_contact(c, wf, contact_id)
            if eid:
                new_ids.append(eid)
        c.commit()
    finally:
        c.close()
    if kick:
        kick_enrollments(new_ids)
    return new_ids


def stop_on_reply(account_id, contact_id):
    c = db()
    rows = c.execute("SELECT we.id, w.trigger_config, w.trigger_type FROM workflow_enrollments we JOIN workflows w ON w.id=we.workflow_id "
                     "WHERE we.contact_id=? AND we.status='active' AND w.account_id=?", (contact_id, account_id)).fetchall()
    for r in rows:
        if jloads(r['trigger_config'], {}).get('stop_on_reply') and r['trigger_type'] != 'customer_replied':
            c.execute("UPDATE workflow_enrollments SET status='stopped', completed_at=? WHERE id=?", (now_iso(), r['id']))
            c.execute('INSERT INTO workflow_logs(enrollment_id, step_index, action_type, status, detail, executed_at) VALUES (?, -1, ?, ?, ?, ?)',
                      (r['id'], 'stop_on_reply', 'done', 'Contact replied — removed from workflow', now_iso()))
    c.commit()
    c.close()


def workflow_worker():
    while True:
        try:
            c = db()
            rows = c.execute("SELECT we.id FROM workflow_enrollments we JOIN workflows w ON w.id=we.workflow_id "
                             "WHERE we.status='active' AND w.status='published' AND (COALESCE(we.next_run_at,'')='' OR we.next_run_at<=?) "
                             "ORDER BY we.id LIMIT 5000", (now_iso(),)).fetchall()
            c.close()
            for r in rows:
                try:
                    process_workflow_enrollment(r['id'])
                except Exception:
                    traceback.print_exc()
        except Exception:
            traceback.print_exc()
        time.sleep(15)

# --- Campaign engine ---

_campaign_wake = threading.Event()
CAMPAIGN_CHUNK = 50


def set_campaign_status(campaign_id, status):
    c = db()
    c.execute('UPDATE campaigns SET status=? WHERE id=?', (status, campaign_id))
    c.commit()
    c.close()


def run_campaign_batch(campaign_id):
    c = db()
    camp = c.execute('SELECT * FROM campaigns WHERE id=?', (campaign_id,)).fetchone()
    if not camp or camp['status'] != 'sending':
        c.close()
        return
    account = c.execute('SELECT * FROM accounts WHERE id=?', (camp['account_id'],)).fetchone()
    drip = int(camp['drip_size'] or 0)
    interval = int(camp['drip_interval'] or 0)
    dripping = drip > 0 and interval > 0
    if (camp['channel'] or 'sms') != 'email':
        resume = sms_quiet_resume(account)
        if resume:
            c.execute('UPDATE campaigns SET next_batch_at=? WHERE id=?', (to_iso(resume), campaign_id))
            c.commit()
            c.close()
            return  # quiet hours: continue when the sending window opens
    rows = c.execute("SELECT id, contact_id FROM campaign_contacts WHERE campaign_id=? AND status='pending' ORDER BY id LIMIT ?",
                     (campaign_id, drip if dripping else CAMPAIGN_CHUNK)).fetchall()
    c.close()
    for r in rows:
        c = db()
        st = c.execute('SELECT status FROM campaigns WHERE id=?', (campaign_id,)).fetchone()
        if not st or st['status'] != 'sending':
            c.close()
            return  # paused or deleted mid-batch
        c.execute("UPDATE campaign_contacts SET status='processing' WHERE id=?", (r['id'],))
        c.commit()
        c.close()
        if (camp['channel'] or 'sms') == 'email':
            res = deliver_email(account, r['contact_id'], camp['subject'], camp['message'], source=f"campaign: {camp['name']}", campaign_id=campaign_id)
        else:
            if sms_quiet_resume(account):
                c = db()
                c.execute("UPDATE campaign_contacts SET status='pending' WHERE id=?", (r['id'],))
                c.commit()
                c.close()
                break  # window closed mid-batch; the post-batch update reschedules
            res = deliver_sms(account, r['contact_id'], camp['message'], source=f"campaign: {camp['name']}", campaign_id=campaign_id)
        c = db()
        if not res['ok'] and res.get('deferred'):
            tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
            c.execute("UPDATE campaign_contacts SET status='pending' WHERE id=?", (r['id'],))
            c.execute('UPDATE campaigns SET next_batch_at=? WHERE id=?', (to_iso(tomorrow), campaign_id))
            c.commit()
            c.close()
            return
        if not res['ok'] and res.get('error') == NO_PROVIDER:
            c.execute("UPDATE campaign_contacts SET status='pending' WHERE id=?", (r['id'],))
            c.execute("UPDATE campaigns SET status='paused' WHERE id=?", (campaign_id,))
            c.commit()
            c.close()
            return
        st = 'sent' if res['ok'] else ('skipped' if res.get('skipped') else 'failed')
        c.execute('UPDATE campaign_contacts SET status=?, sent_at=?, error=?, message_id=? WHERE id=?', (st, now_iso(), '' if res['ok'] else res['error'], res.get('message_id'), r['id']))
        c.commit()
        c.close()
    c = db()
    r = c.execute("SELECT SUM(status='sent') s, SUM(status='failed') f, COUNT(*) t, SUM(status='pending') p FROM campaign_contacts WHERE campaign_id=?", (campaign_id,)).fetchone()
    c.execute('UPDATE campaigns SET sent_count=?, failed_count=?, total_count=? WHERE id=?', (r['s'] or 0, r['f'] or 0, r['t'] or 0, campaign_id))
    if not r['p']:
        c.execute("UPDATE campaigns SET status='completed', completed_at=?, next_batch_at='' WHERE id=? AND status='sending'", (now_iso(), campaign_id))
    elif (camp['channel'] or 'sms') != 'email' and sms_quiet_resume(account):
        c.execute('UPDATE campaigns SET next_batch_at=? WHERE id=?', (to_iso(sms_quiet_resume(account)), campaign_id))
    elif dripping:
        c.execute('UPDATE campaigns SET next_batch_at=? WHERE id=?', (to_iso(now_dt() + timedelta(minutes=interval)), campaign_id))
    else:
        _campaign_wake.set()
    c.commit()
    c.close()


def campaign_worker():
    while True:
        try:
            c = db()
            now = now_iso()
            c.execute("UPDATE campaigns SET status='sending', started_at=?, next_batch_at='' WHERE status='scheduled' AND scheduled_at!='' AND scheduled_at<=?", (now, now))
            c.commit()
            ids = [r['id'] for r in c.execute("SELECT id FROM campaigns WHERE status='sending' AND (COALESCE(next_batch_at,'')='' OR next_batch_at<=?)", (now,))]
            c.close()
            for cid in ids:
                try:
                    run_campaign_batch(cid)
                except Exception:
                    traceback.print_exc()
        except Exception:
            traceback.print_exc()
        _campaign_wake.wait(5)
        _campaign_wake.clear()

# --- CSV import engine ---

IMPORT_SYNONYMS = {
    'first_name': ['firstname', 'first', 'fname', 'givenname', 'forename', 'ownerfirstname'],
    'last_name': ['lastname', 'last', 'lname', 'surname', 'familyname', 'ownerlastname'],
    'name': ['name', 'fullname', 'contactname', 'contact', 'ownername', 'customername', 'leadname', 'owner'],
    'phone': ['phone', 'phonenumber', 'mobile', 'mobilephone', 'mobilenumber', 'cell', 'cellphone', 'cellnumber', 'telephone', 'tel',
              'phone1', 'primaryphone', 'number', 'wireless', 'phonemobile', 'contactphone'],
    'email': ['email', 'emailaddress', 'mail', 'email1', 'primaryemail', 'emails', 'contactemail'],
    'company_name': ['company', 'companyname', 'business', 'businessname', 'organization', 'organisation', 'org'],
    'address1': ['address', 'address1', 'streetaddress', 'street', 'addressline1', 'propertyaddress', 'mailingaddress', 'addr'],
    'city': ['city', 'town', 'propertycity', 'mailingcity'],
    'state': ['state', 'province', 'region', 'st', 'propertystate', 'mailingstate'],
    'postal_code': ['zip', 'zipcode', 'postalcode', 'postcode', 'zip5', 'propertyzip', 'mailingzip'],
    'country': ['country', 'countrycode'],
    'website': ['website', 'url', 'site', 'web', 'websiteurl'],
    'date_of_birth': ['dob', 'dateofbirth', 'birthday', 'birthdate'],
    'timezone': ['timezone', 'tz'],
    'source': ['source', 'leadsource', 'contactsource'],
    'tags': ['tags', 'tag', 'labels', 'label'],
    'notes': ['notes', 'note', 'comments', 'comment', 'description'],
    'dnd': ['dnd', 'donotdisturb', 'donotcontact', 'optedout', 'optout', 'unsubscribed'],
}


def _norm_header(h):
    return re.sub(r'[^a-z0-9]', '', str(h).lower())


def suggest_mapping(headers, cf_defs):
    lookup = {}
    for d in cf_defs:
        lookup[_norm_header(d['field_key'])] = 'cf:' + d['field_key']
        lookup[_norm_header(d['label'])] = 'cf:' + d['field_key']
    for target, syns in IMPORT_SYNONYMS.items():  # standard fields win over custom
        for s in [target, STD_LABELS.get(target, '')] + syns:
            if s:
                lookup[_norm_header(s)] = target
    used, mapping = set(), {}
    for h in headers:
        target = lookup.get(_norm_header(h), '')
        if target and target in used and target not in ('tags', 'notes'):
            target = ''
        if target:
            used.add(target)
        mapping[h] = target
    return mapping


def decode_upload(raw):
    for enc in ('utf-8-sig', 'cp1252'):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode('latin-1')


def read_csv_text(text, delimiter=None):
    if not delimiter:
        try:
            delimiter = csv.Sniffer().sniff(text[:20000], delimiters=',;\t|').delimiter
        except csv.Error:
            delimiter = ','
    rows = [r for r in csv.reader(io.StringIO(text, newline=''), delimiter=delimiter) if any(str(x).strip() for x in r)]
    if not rows:
        return delimiter, [], []
    headers, seen = [], {}
    for i, h in enumerate(rows[0]):
        h = str(h).strip().strip('\ufeff') or f'Column {i + 1}'
        if h in seen:
            seen[h] += 1
            h = f'{h} ({seen[h]})'
        else:
            seen[h] = 1
        headers.append(h)
    return delimiter, headers, rows[1:]


def slug_key(label):
    k = re.sub(r'[^a-z0-9]+', '_', str(label).lower()).strip('_')
    if not k or not k[0].isalpha():
        k = 'cf_' + k
    return k[:50].rstrip('_')


def create_cf_def(c, account_id, label, field_type='text', options=None):
    label = str(label).strip()[:100]
    if not label:
        raise ValueError('Label required')
    base = slug_key(label)
    if base in RESERVED_CF_KEYS:
        base = 'cf_' + base
    key, n = base, 2
    while c.execute('SELECT 1 FROM custom_field_defs WHERE account_id=? AND field_key=?', (account_id, key)).fetchone():
        key = f'{base[:46]}_{n}'
        n += 1
    pos = c.execute('SELECT COALESCE(MAX(position),0)+1 FROM custom_field_defs WHERE account_id=?', (account_id,)).fetchone()[0]
    c.execute('INSERT INTO custom_field_defs(account_id, field_key, label, field_type, options, position, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)',
              (account_id, key, label, field_type if field_type in CF_TYPES else 'text', json.dumps(options or []), pos, now_iso()))
    return key


def run_import_job(job_id):
    c = db()
    job = c.execute('SELECT * FROM import_jobs WHERE id=?', (job_id,)).fetchone()
    account_id = job['account_id']
    opts = jloads(job['options'], {})
    mapping = opts.get('mapping') or {}
    global_tags = split_tags(opts.get('tags', []))
    mode = opts.get('duplicate_mode', 'update')
    do_trigger = bool(opts.get('trigger_workflows'))
    source = (opts.get('source') or 'csv-import').strip()[:100]
    multi_notes = sum(1 for t in mapping.values() if t == 'notes') > 1
    errors, created_ids, tag_events = [], [], []
    created = updated = skipped = processed = 0
    try:
        with open(os.path.join(IMPORT_DIR, f'{job_id}.csv'), encoding='utf-8', newline='') as f:
            text = f.read()
        _, headers, rows = read_csv_text(text, job['delimiter'])
        idx = {h: i for i, h in enumerate(headers)}
        for rownum, row in enumerate(rows, start=2):
            processed += 1
            vals, custom_raw, tags, notes, dnd = {}, {}, list(global_tags), [], None
            for h, target in mapping.items():
                if not target or h not in idx:
                    continue
                i = idx[h]
                raw = str(row[i]).strip() if i < len(row) else ''
                if raw == '':
                    continue
                if target in STD_KEYS:
                    vals[target] = raw
                elif target == 'tags':
                    tags += split_tags(raw)
                elif target == 'notes':
                    notes.append(f'{h}: {raw}' if multi_notes else raw)
                elif target == 'dnd':
                    dnd = 1 if raw.lower() in TRUE_WORDS else 0
                elif target.startswith('cf:'):
                    custom_raw[target[3:]] = raw
            cols, warns = contact_columns(vals, strict=False)
            if not cols.get('phone') and not cols.get('email'):
                skipped += 1
                if len(errors) < 500:
                    errors.append({'row': rownum, 'error': 'Skipped — no valid phone or email' + (f" ({'; '.join(warns)})" if warns else '')})
                continue
            if warns and len(errors) < 500:
                errors.append({'row': rownum, 'error': 'Imported, but ' + '; '.join(warns) + ' was left blank'})
            custom = clean_custom_values(c, account_id, custom_raw)
            if dnd is not None:
                cols['dnd'] = dnd
            existing = find_duplicate(c, account_id, cols.get('phone'), cols.get('email')) if mode in ('update', 'skip') else None
            if existing and mode == 'skip':
                skipped += 1
                continue
            if existing:
                update_contact_row(c, existing, cols, custom, only_fill=True)
                cid = existing['id']
                updated += 1
            else:
                cols['source'] = cols.get('source') or source
                cid = insert_contact(c, account_id, cols, custom)
                created += 1
                created_ids.append(cid)
                log_activity(c, cid, account_id, 'created', f'Imported from {job["filename"]}')
            if tags:
                tag_events += [(cid, t) for t in add_tags(c, account_id, cid, tags)]
            for n in notes:
                c.execute('INSERT INTO notes(contact_id, account_id, body, created_at) VALUES (?, ?, ?, ?)', (cid, account_id, n[:5000], now_iso()))
            if processed % 250 == 0:
                c.execute('UPDATE import_jobs SET processed=?, created=?, updated=?, skipped=? WHERE id=?', (processed, created, updated, skipped, job_id))
                c.commit()
        c.execute("UPDATE import_jobs SET status='completed', processed=?, created=?, updated=?, skipped=?, errors=?, finished_at=? WHERE id=?",
                  (processed, created, updated, skipped, json.dumps(errors), now_iso(), job_id))
        c.commit()
    except Exception as e:
        traceback.print_exc()
        c.rollback()
        errors.append({'row': 0, 'error': f'Import stopped: {e}'})
        c.execute("UPDATE import_jobs SET status='failed', errors=?, finished_at=? WHERE id=?", (json.dumps(errors), now_iso(), job_id))
        c.commit()
        do_trigger = False
    finally:
        c.close()
    try:
        os.remove(os.path.join(IMPORT_DIR, f'{job_id}.csv'))
    except OSError:
        pass
    if do_trigger:
        for cid in created_ids:
            trigger_workflows('contact_created', cid, account_id, kick=False)
        for cid, t in tag_events:
            trigger_workflows('tag_added', cid, account_id, {'tag': t}, kick=False)

# --- Pages: setup / login ---

SETUP_HTML = '''<!DOCTYPE html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>KoldEmail CRM — Setup</title>
<style>*{box-sizing:border-box;margin:0;padding:0}body{font-family:system-ui,-apple-system,sans-serif;background:#0a0c12;color:#e4e7ef;min-height:100vh;display:flex;align-items:center;justify-content:center}.setup{max-width:480px;width:100%;padding:20px}.logo{text-align:center;margin-bottom:30px}.logo h1{color:#8c72f5;font-size:36px}.logo p{color:#a5aec0;margin-top:5px}.card{background:#121622;border:1px solid #ffffff17;border-radius:16px;padding:30px}.form-group{margin-bottom:16px}label{display:block;margin-bottom:6px;color:#a5aec0;font-size:14px}input{width:100%;padding:12px;background:#0b0e17;border:1px solid #ffffff20;border-radius:8px;color:#fff;font-size:15px}button{width:100%;padding:14px;background:#8c72f5;color:white;border:0;border-radius:8px;font-size:16px;font-weight:600;cursor:pointer;margin-top:10px}.err{color:#ef4444;margin-bottom:10px;display:none}</style></head><body>
<div class="setup"><div class="logo"><h1>KoldEmail CRM</h1><p>Create the first admin account</p></div><div class="card"><div class="err" id="err"></div>
<div class="form-group"><label>Business name</label><input id="name" placeholder="My Business"></div>
<div class="form-group"><label>Your email (used to sign in)</label><input id="email" type="email" placeholder="you@example.com"></div>
<button onclick="go()">Create account</button></div></div>
<script>async function go(){const name=document.getElementById('name').value.trim(),email=document.getElementById('email').value.trim();const r=await fetch('/api/setup',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name,email})});const d=await r.json();if(d.ok){location.href='/login?email='+encodeURIComponent(email)}else{const e=document.getElementById('err');e.textContent=d.error||'Setup failed';e.style.display='block'}}</script></body></html>'''

LOGIN_HTML = '''<!DOCTYPE html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>KoldEmail CRM — Login</title>
<style>*{box-sizing:border-box;margin:0;padding:0}body{font-family:system-ui,-apple-system,sans-serif;background:#0a0c12;color:#e4e7ef;min-height:100vh;display:flex;align-items:center;justify-content:center}.login{max-width:400px;width:100%;padding:20px}.logo{text-align:center;margin-bottom:30px}.logo h1{color:#8c72f5;font-size:32px}.logo p{color:#a5aec0;margin-top:5px}.card{background:#121622;border:1px solid #ffffff17;border-radius:16px;padding:30px}.card h2{color:#8c72f5;margin-bottom:20px;font-size:20px}.form-group{margin-bottom:16px}label{display:block;margin-bottom:6px;color:#a5aec0;font-size:14px}input{width:100%;padding:12px;background:#0b0e17;border:1px solid #ffffff20;border-radius:8px;color:#fff;font-size:15px}input:focus{outline:none;border-color:#8c72f5}button{width:100%;padding:14px;background:#8c72f5;color:white;border:0;border-radius:8px;font-size:16px;font-weight:600;cursor:pointer;margin-top:10px}button:disabled{opacity:.6}.hint{font-size:13px;color:#a5aec0;margin-top:15px;text-align:center}.hint a{color:#8c72f5}.msg{padding:10px;border-radius:8px;margin-bottom:15px;display:none}.error{background:#ef444420;border:1px solid #ef4444;color:#ef4444}.success{background:#39ff1420;border:1px solid #39ff14;color:#39ff14}.code-input{letter-spacing:8px;text-align:center;font-size:24px;font-family:monospace}</style></head><body>
<div class="login"><div class="logo"><h1>KoldEmail CRM</h1><p id="subtitle">Sign in to your account</p></div><div class="card"><div class="msg" id="msg"></div>
<div id="email-step"><h2>Enter your email</h2><div class="form-group"><label>Email address</label><input id="email" type="email" placeholder="you@example.com" autofocus></div><button id="email-btn" onclick="sendCode()">Send Login Code</button><p class="hint">No password needed. We'll email you a 6-digit code.</p></div>
<div id="code-step" style="display:none"><h2>Enter the code</h2><div class="form-group"><label>6-digit code from your email</label><input id="code" class="code-input" maxlength="6" inputmode="numeric" autocomplete="one-time-code" placeholder="000000"></div><button onclick="verifyCode()">Verify &amp; Sign In</button><p class="hint"><a href="#" onclick="showEmailStep();return false">Use a different email</a> · <a href="#" onclick="sendCode();return false">Resend code</a></p></div>
{% if allow_signup %}<p class="hint" id="toggle" style="margin-top:20px">Don't have an account? <a href="#" onclick="showRegister();return false">Create one</a></p>{% endif %}</div></div>
<script>
let mode='login';
function show(m,ok){const e=document.getElementById('msg');e.textContent=m;e.className='msg '+(ok?'success':'error');e.style.display='block'}
function showEmailStep(){document.getElementById('email-step').style.display='block';document.getElementById('code-step').style.display='none'}
function showRegister(){mode='register';document.getElementById('subtitle').textContent='Create your account';document.getElementById('email-btn').textContent='Create Account';document.getElementById('toggle').innerHTML='Already have an account? <a href="/login">Sign in</a>'}
async function post(u,b){const r=await fetch(u,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)});return r.json()}
async function sendCode(){const email=document.getElementById('email').value.trim();if(!email){show('Enter your email');return}const btn=document.getElementById('email-btn');btn.disabled=true;const d=await post(mode==='register'?'/api/auth/register':'/api/auth/login',{email,name:email.split('@')[0]});btn.disabled=false;if(d.ok){show('Check your email for a 6-digit code',true);document.getElementById('email-step').style.display='none';document.getElementById('code-step').style.display='block';document.getElementById('code').focus();mode='login'}else{show(d.error||'Failed to send code')}}
async function verifyCode(){const email=document.getElementById('email').value.trim(),code=document.getElementById('code').value.trim();if(!code){show('Enter the code');return}const d=await post('/api/auth/verify',{email,code});if(d.ok){location.href='/dashboard'}else{show(d.error||'Invalid code')}}
document.getElementById('email').addEventListener('keydown',e=>{if(e.key==='Enter')sendCode()});document.getElementById('code').addEventListener('keydown',e=>{if(e.key==='Enter')verifyCode()});
const pre=new URLSearchParams(location.search).get('email');if(pre)document.getElementById('email').value=pre;

{% if start_signup %}showRegister();{% endif %}
</script><p style="text-align:center;font-size:12px;opacity:.7;margin-top:18px"><a href="/privacy" style="color:inherit">Privacy Policy</a> · <a href="/terms" style="color:inherit">Terms of Service</a></p>
</body></html>'''


@app.get('/setup')
def setup_page():
    if not needs_setup():
        return redirect('/dashboard')
    return render_template_string(SETUP_HTML)


@app.post('/api/setup')
def setup_api():
    if not needs_setup():
        return err('Already set up')
    d = req_json()
    name = str(d.get('name', '')).strip()
    email = str(d.get('email', '')).strip().lower()
    if not name:
        return err('Name required')
    if not EMAIL_RE.match(email):
        return err('Valid email required')
    c = db()
    aid = c.execute('INSERT INTO accounts(name, api_key, created_at) VALUES (?, ?, ?)', (name, 'ok_' + secrets.token_urlsafe(24), now_iso())).lastrowid
    c.execute('INSERT OR IGNORE INTO users(account_id, email, name, is_admin, created_at) VALUES (?, ?, ?, 1, ?)', (aid, email, email.split('@')[0], now_iso()))
    c.commit()
    c.close()
    return jsonify({'ok': True}), 201


@app.get('/login')
def login_page():
    return render_template_string(LOGIN_HTML, allow_signup=ALLOW_SIGNUP, start_signup=False)


@app.get('/signup')
@app.get('/register')
def signup_page():
    """Opens the login page in 'Create your account' mode (linked from koldemail.com)."""
    if not ALLOW_SIGNUP:
        return redirect('/login')
    return render_template_string(LOGIN_HTML, allow_signup=True, start_signup=True)


@app.get('/logout')
def logout():
    session.clear()
    return redirect('/login')

# --- Email auth ---


def issue_login_code(c, email):
    recent = c.execute('SELECT COUNT(*) FROM login_codes WHERE email=? AND created_at>?', (email, to_iso(now_dt() - timedelta(minutes=15)))).fetchone()[0]
    if recent >= 5:
        return None
    code = generate_code()
    c.execute('INSERT INTO login_codes(email, code, expires_at, created_at) VALUES (?, ?, ?, ?)', (email, code, to_iso(now_dt() + timedelta(minutes=10)), now_iso()))
    c.commit()
    return code


@app.post('/api/auth/register')
def auth_register():
    if not ALLOW_SIGNUP:
        return err('Sign-ups are disabled. Ask an admin to invite you.', 403)
    d = req_json()
    email = str(d.get('email', '')).strip().lower()
    name = str(d.get('name', '')).strip()
    if not EMAIL_RE.match(email):
        return err('Valid email required')
    c = db()
    if c.execute('SELECT 1 FROM users WHERE email=?', (email,)).fetchone():
        c.close()
        return err('Email already registered. Try logging in.', 409)
    aid = c.execute('INSERT INTO accounts(name, api_key, created_at) VALUES (?, ?, ?)', (name or email.split('@')[0], 'ok_' + secrets.token_urlsafe(24), now_iso())).lastrowid
    c.execute('INSERT INTO users(account_id, email, name, is_admin, created_at) VALUES (?, ?, ?, 1, ?)', (aid, email, name, now_iso()))
    c.commit()
    code = issue_login_code(c, email)
    c.close()
    if not send_email(email, 'Your KoldEmail CRM login code', f'Your code is: {code}\n\nExpires in 10 minutes.'):
        return err('Account created, but the login email could not be sent. Try "Sign in" again shortly.', 502)
    return jsonify({'ok': True, 'message': 'Check your email for a login code'}), 201


@app.post('/api/auth/login')
def auth_login():
    email = str(req_json().get('email', '')).strip().lower()
    if not EMAIL_RE.match(email):
        return err('Valid email required')
    c = db()
    user = c.execute('SELECT * FROM users WHERE email=? AND active=1', (email,)).fetchone()
    if not user:
        c.close()
        return err('Email not found. Register first.', 404)
    code = issue_login_code(c, email)
    c.close()
    if not code:
        return err('Too many codes requested. Wait 15 minutes and try again.', 429)
    if not send_email(email, 'Your KoldEmail CRM login code', f'Your code is: {code}\n\nExpires in 10 minutes.'):
        return err('Could not send the login email. Try again shortly.', 502)
    return jsonify({'ok': True, 'message': 'Check your email for a login code'})


@app.post('/api/auth/verify')
def auth_verify():
    d = req_json()
    email = str(d.get('email', '')).strip().lower()
    code = re.sub(r'\D', '', str(d.get('code', '')))
    if not email or not code:
        return err('Email and code required')
    c = db()
    row = c.execute('SELECT * FROM login_codes WHERE email=? AND used=0 AND expires_at>? ORDER BY id DESC LIMIT 1', (email, now_iso())).fetchone()
    if not row or (row['attempts'] or 0) >= 5:
        c.close()
        return err('Invalid or expired code. Request a new one.', 401)
    if not hmac.compare_digest(row['code'], code):
        c.execute('UPDATE login_codes SET attempts=COALESCE(attempts,0)+1 WHERE id=?', (row['id'],))
        c.commit()
        c.close()
        return err('Invalid code', 401)
    c.execute('UPDATE login_codes SET used=1 WHERE email=? AND used=0', (email,))
    user = c.execute('SELECT u.* FROM users u JOIN accounts a ON a.id=u.account_id WHERE u.email=? AND u.active=1 AND a.active=1', (email,)).fetchone()
    if user:
        c.execute('UPDATE users SET last_login_at=? WHERE id=?', (now_iso(), user['id']))
    c.commit()
    c.close()
    if not user:
        return err('User not found', 404)
    session.clear()
    session.permanent = True
    session['user_id'] = user['id']
    session['account_id'] = user['account_id']
    session['user_email'] = email
    return jsonify({'ok': True, 'email': email})

# --- Dashboard shell ---


@app.get('/dashboard')
@require_auth
def dashboard():
    html = (BASE_DIR / 'templates' / 'dashboard.html').read_text(encoding='utf-8')
    try:
        v = int(max((BASE_DIR / 'static' / f).stat().st_mtime for f in ('app.js', 'app.css')))
    except OSError:
        v = 0
    resp = Response(html.replace('{{VERSION}}', str(v)), mimetype='text/html')
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@app.get('/')
def index():
    if needs_setup():
        return redirect('/setup')
    if not get_account():
        return redirect('/login')
    return redirect('/dashboard')


@app.get('/health')
def health():
    return jsonify({'ok': True, 'service': 'koldemail', 'time': now_iso()})

# --- Accounts / sub-accounts ---


def acct_brief(a):
    return {'id': a['id'], 'name': a['name'], 'twilio_phone': a['twilio_phone'], 'parent_account_id': a['parent_account_id']}


@app.get('/api/accounts')
@require_auth
def list_accounts():
    c = db()
    ids = accessible_account_ids(c, g.home_id)
    rows = c.execute(f"SELECT * FROM accounts WHERE id IN ({','.join('?' * len(ids))}) AND active=1 ORDER BY (id!=?), name", ids + [g.home_id]).fetchall()
    c.close()
    home = next((acct_brief(r) for r in rows if r['id'] == g.home_id), None)
    subs = [dict(acct_brief(r), created_at=r['created_at'], active=r['active']) for r in rows if r['id'] != g.home_id]
    return jsonify({'current': acct_brief(g.account), 'home': home, 'sub_accounts': subs})


@app.post('/api/accounts')
@require_auth
def create_sub_account():
    d = req_json()
    name = str(d.get('name', '')).strip()
    if not name:
        return err('Name required')
    phone = ''
    if d.get('twilio_phone'):
        phone = normalize_phone(d['twilio_phone'])
        if not phone:
            return err('Invalid Twilio phone number')
    c = db()
    home = c.execute('SELECT * FROM accounts WHERE id=?', (g.home_id,)).fetchone()
    if home['parent_account_id']:
        c.close()
        return err('Sub-accounts can only be created from the main (agency) account', 403)
    aid = c.execute('INSERT INTO accounts(name, api_key, parent_account_id, twilio_sid, twilio_token, twilio_phone, timezone, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                    (name, 'ok_' + secrets.token_urlsafe(24), g.home_id, str(d.get('twilio_sid', '')).strip(), str(d.get('twilio_token', '')).strip(), phone,
                     home['timezone'] or 'America/New_York', now_iso())).lastrowid
    c.commit()
    acct = c.execute('SELECT * FROM accounts WHERE id=?', (aid,)).fetchone()
    c.close()
    return jsonify({'account': acct_brief(acct)}), 201


@app.patch('/api/accounts/<int:account_id>')
@require_auth
def update_sub_account(account_id):
    d = req_json()
    c = db()
    sub = c.execute('SELECT * FROM accounts WHERE id=? AND parent_account_id=?', (account_id, g.home_id)).fetchone()
    if not sub:
        c.close()
        return err('Not found', 404)
    sets, vals = [], []
    for k in ['name', 'twilio_sid', 'twilio_token', 'twilio_phone', 'sendivo_key', 'sendivo_base', 'sms_webhook_url', 'auto_reply', 'auto_reply_enabled', 'active']:
        if k in d:
            sets.append(f'{k}=?')
            vals.append(normalize_phone(d[k]) if k == 'twilio_phone' and d[k] else d[k])
    if not sets:
        c.close()
        return err('No valid fields')
    c.execute(f"UPDATE accounts SET {','.join(sets)} WHERE id=?", vals + [account_id])
    c.commit()
    acct = c.execute('SELECT * FROM accounts WHERE id=?', (account_id,)).fetchone()
    c.close()
    return jsonify({'account': acct_brief(acct)})


@app.post('/api/accounts/<int:account_id>/switch')
@require_auth
def switch_account(account_id):
    if not g.user:
        return err('Account switching requires a signed-in user (not an API key)')
    c = db()
    acct = c.execute('SELECT * FROM accounts WHERE id=? AND active=1', (account_id,)).fetchone() if account_id in accessible_account_ids(c, g.home_id) else None
    c.close()
    if not acct:
        return err('Not found', 404)
    session['account_id'] = account_id
    return jsonify({'ok': True, 'account': {'id': acct['id'], 'name': acct['name']}})


@app.post('/api/accounts/switch-back')
@require_auth
def switch_back():
    session['account_id'] = g.home_id
    return jsonify({'ok': True, 'account': {'id': g.home_id}})

# --- Users ---


@app.get('/api/users')
@require_auth
def list_users():
    c = db()
    ids = accessible_account_ids(c, g.home_id)
    rows = c.execute(f"SELECT u.id, u.email, u.name, u.is_admin, u.account_id, u.created_at, u.last_login_at, a.name AS account_name FROM users u JOIN accounts a ON a.id=u.account_id "
                     f"WHERE u.active=1 AND u.account_id IN ({','.join('?' * len(ids))}) ORDER BY u.created_at", ids).fetchall()
    c.close()
    return jsonify({'users': [dict(r) for r in rows], 'me': g.user['id'] if g.user else None})


@app.post('/api/users')
@require_auth
def invite_user():
    d = req_json()
    email = str(d.get('email', '')).strip().lower()
    name = str(d.get('name', '')).strip()
    try:
        account_id = int(d.get('account_id') or g.account['id'])
    except (TypeError, ValueError):
        return err('Bad account_id')
    if not EMAIL_RE.match(email):
        return err('Valid email required')
    c = db()
    if account_id not in accessible_account_ids(c, g.home_id):
        c.close()
        return err('Account not found', 404)
    existing = c.execute('SELECT * FROM users WHERE email=?', (email,)).fetchone()
    if existing and existing['active']:
        c.close()
        return err('A user with that email already exists', 409)
    if existing:
        c.execute('UPDATE users SET account_id=?, name=?, is_admin=?, active=1 WHERE id=?', (account_id, name, 1 if d.get('is_admin') else 0, existing['id']))
    else:
        c.execute('INSERT INTO users(account_id, email, name, is_admin, created_at) VALUES (?, ?, ?, ?, ?)', (account_id, email, name, 1 if d.get('is_admin') else 0, now_iso()))
    c.commit()
    c.close()
    sent = send_email(email, "You've been invited to KoldEmail CRM",
                      f"You've been invited to join KoldEmail CRM.\n\nSign in at {base_url()}/login?email={email}\nEnter your email and we'll send you a 6-digit code.")
    return jsonify({'ok': True, 'email_sent': sent}), 201


@app.delete('/api/users/<int:user_id>')
@require_auth
def remove_user(user_id):
    c = db()
    ids = accessible_account_ids(c, g.home_id)
    user = c.execute(f"SELECT * FROM users WHERE id=? AND account_id IN ({','.join('?' * len(ids))})", [user_id] + ids).fetchone()
    if not user:
        c.close()
        return err('Not found', 404)
    if g.user and user['id'] == g.user['id']:
        c.close()
        return err("You can't remove yourself")
    c.execute('UPDATE users SET active=0 WHERE id=?', (user_id,))
    c.commit()
    c.close()
    return jsonify({'ok': True})

# --- Me / settings ---


def mask(v):
    v = v or ''
    return ('•' * 8 + v[-4:]) if len(v) > 4 else ('•' * len(v))


@app.get('/api/me')
@require_auth
def me():
    a = g.account
    return jsonify({'id': a['id'], 'name': a['name'], 'twilio_phone': a['twilio_phone'], 'auto_reply_enabled': bool(a['auto_reply_enabled']),
                    'ai_enabled': bool(a['ai_enabled']), 'is_home': a['id'] == g.home_id, 'home_id': g.home_id, 'timezone': a['timezone'],
                    'user': {'id': g.user['id'], 'email': g.user['email'], 'name': g.user['name'], 'is_admin': bool(g.user['is_admin'])} if g.user else None})


@app.get('/api/settings')
@require_auth
def get_settings():
    a = g.account
    provider = sms_provider_name(a)
    c = db()
    widget_key = ensure_widget_key(c, a)
    c.close()
    return jsonify({
        'name': a['name'], 'business_email': a['business_email'], 'business_phone': a['business_phone'], 'business_address': a['business_address'],
        'business_website': a['business_website'], 'timezone': a['timezone'] or 'America/New_York',
        'twilio_sid': a['twilio_sid'], 'twilio_token_set': bool(a['twilio_token']), 'twilio_token_masked': mask(a['twilio_token']), 'twilio_phone': a['twilio_phone'],
        'sendivo_key_set': bool(a['sendivo_key']), 'sendivo_key_masked': mask(a['sendivo_key']), 'sendivo_base': a['sendivo_base'], 'sendivo_from': a['sendivo_from'],
        'sms_provider_choice': a['sms_provider'] or '', 'sendivo_inbound_webhook': base_url() + '/webhooks/sms/sendivo/' + a['api_key'],
        'sendivo_secret_set': bool(a['sendivo_webhook_secret']),
        'email_provider': a['email_provider'] or '', 'email_preset': a['email_preset'] or '', 'smtp_host': a['smtp_host'], 'smtp_port': a['smtp_port'],
        'smtp_security': a['smtp_security'], 'smtp_user': a['smtp_user'], 'smtp_pass_set': bool(a['smtp_pass']), 'email_from_name': a['email_from_name'],
        'email_from_address': a['email_from_address'], 'email_daily_limit': a['email_daily_limit'], 'imap_enabled': a['imap_enabled'], 'imap_host': a['imap_host'],
        'imap_port': a['imap_port'], 'imap_user': a['imap_user'], 'imap_pass_set': bool(a['imap_pass']), 'imap_status': a['imap_status'],
        'system_email_from': os.environ.get('SMTP_FROM', 'noreply@koldemail.com'),
        'quiet_hours_enabled': a['quiet_hours_enabled'], 'quiet_start': a['quiet_start'], 'quiet_end': a['quiet_end'], 'quiet_days': a['quiet_days'],
        'track_email_clicks': a['track_email_clicks'],
        'review_link': a['review_link'], 'review_message': a['review_message'] or DEFAULT_REVIEW_MESSAGE, 'review_threshold': a['review_threshold'],
        'missed_call_enabled': a['missed_call_enabled'], 'missed_call_forward': a['missed_call_forward'], 'missed_call_message': a['missed_call_message'] or DEFAULT_MISSED_CALL_MESSAGE,
        'voice_webhook': f"{BASE_URL or request.host_url.rstrip('/')}/webhooks/voice/twilio",
        'chat_widget_enabled': a['chat_widget_enabled'], 'chat_widget_color': a['chat_widget_color'] or '#2563eb', 'chat_widget_greeting': a['chat_widget_greeting'],
        'chat_widget_reply': a['chat_widget_reply'] or DEFAULT_CHAT_REPLY, 'widget_key': widget_key, 'sendivo_reply_tags': a['sendivo_reply_tags'], 'sendivo_optout_sync': a['sendivo_optout_sync'],
        'sms_webhook_url': a['sms_webhook_url'],
        'auto_reply': a['auto_reply'], 'auto_reply_enabled': bool(a['auto_reply_enabled']),
        'ai_provider': a['ai_provider'] or 'openai', 'ai_key_set': bool(a['ai_key']), 'ai_key_masked': mask(a['ai_key']), 'ai_model': a['ai_model'],
        'ai_prompt': a['ai_prompt'], 'ai_enabled': bool(a['ai_enabled']),
        'api_key': a['api_key'], 'inbound_sms_webhook': base_url() + '/webhooks/sms/twilio',
        'generic_inbound_webhook': base_url() + '/webhooks/sms/inbound/' + a['api_key'], 'sms_provider': provider,
    })


SETTINGS_FIELDS = ['name', 'business_email', 'business_phone', 'business_address', 'business_website', 'timezone', 'twilio_sid', 'twilio_token', 'twilio_phone',
                   'sendivo_key', 'sendivo_base', 'sendivo_from', 'sms_provider', 'sendivo_webhook_secret', 'sendivo_reply_tags', 'sendivo_optout_sync', 'email_provider', 'email_preset', 'smtp_host', 'smtp_port',
                   'smtp_security', 'smtp_user', 'smtp_pass', 'email_from_name', 'email_from_address', 'email_daily_limit', 'imap_enabled', 'imap_host',
                   'imap_port', 'imap_user', 'imap_pass', 'quiet_hours_enabled', 'quiet_start', 'quiet_end', 'quiet_days', 'track_email_clicks', 'review_link', 'review_message', 'review_threshold', 'missed_call_enabled', 'missed_call_forward', 'missed_call_message', 'chat_widget_enabled', 'chat_widget_color', 'chat_widget_greeting', 'chat_widget_reply', 'sms_webhook_url', 'auto_reply', 'auto_reply_enabled', 'ai_provider', 'ai_key', 'ai_model', 'ai_prompt', 'ai_enabled']
SECRET_FIELDS = {'twilio_token', 'sendivo_key', 'ai_key', 'sendivo_webhook_secret', 'smtp_pass', 'imap_pass'}


def save_settings(d):
    sets, vals = [], []
    for k in SETTINGS_FIELDS:
        if k not in d or d[k] is None:
            continue
        v = d[k]
        if k in SECRET_FIELDS:
            v = str(v).strip()
            if v == '' or v.startswith('•'):
                continue  # blank = keep the stored secret
            if v == '__clear__':
                v = ''
        elif k in ('auto_reply_enabled', 'ai_enabled', 'sendivo_reply_tags', 'sendivo_optout_sync', 'imap_enabled', 'quiet_hours_enabled', 'track_email_clicks', 'missed_call_enabled', 'chat_widget_enabled'):
            v = 1 if v in (1, True, '1', 'true', 'on') else 0
        else:
            v = str(v).strip()
        if k == 'twilio_phone' and v:
            p = normalize_phone(v)
            if not p:
                raise ValueError('Twilio phone must be a valid number, e.g. +15551234567')
            v = p
        if k == 'sendivo_from' and v:
            p = normalize_phone(v)
            if not p:
                raise ValueError('Sendivo "from" number must be a valid phone number')
            v = p
        if k in ('smtp_port', 'imap_port', 'email_daily_limit'):
            try:
                v = int(str(v).strip() or 0)
            except ValueError:
                raise ValueError(f'{k.replace("_", " ").capitalize()} must be a number')
            if k != 'email_daily_limit' and not 1 <= v <= 65535:
                raise ValueError('Port must be between 1 and 65535')
            if k == 'email_daily_limit' and not 0 <= v <= 100000:
                raise ValueError('Daily limit must be between 0 and 100000')
        if k == 'review_link' and v and not re.match(r'^https?://\S+$', v):
            raise ValueError('Paste your full review link, starting with https://')
        if k == 'review_threshold':
            try:
                v = max(1, min(5, int(v)))
            except (TypeError, ValueError):
                raise ValueError('Rating threshold must be 1-5')
        if k == 'missed_call_forward' and v:
            p = normalize_phone(v)
            if not p:
                raise ValueError('Forward-to must be a valid phone number')
            v = p
        if k == 'chat_widget_color' and v and not re.fullmatch(r'#[0-9a-fA-F]{6}', v):
            raise ValueError('Color must look like #2563eb')
        if k in ('quiet_start', 'quiet_end') and not re.fullmatch(r'([01]?\d|2[0-3]):[0-5]\d', v):
            raise ValueError('Times must look like 09:00 or 20:30')
        if k == 'quiet_days':
            v = ''.join(sorted({ch for ch in v if ch in '0123456'}))
            if not v:
                raise ValueError('Pick at least one sending day')
        if k == 'smtp_security' and v not in ('starttls', 'ssl', 'none'):
            raise ValueError('Security must be starttls, ssl or none')
        if k == 'email_provider' and v not in ('', 'smtp'):
            raise ValueError('Email provider must be smtp or blank')
        if k in ('smtp_host', 'imap_host') and v and not re.fullmatch(r'[A-Za-z0-9.-]{3,253}', v):
            raise ValueError('Server name looks wrong — use something like smtp.gmail.com')
        if k == 'email_from_address' and v:
            if not EMAIL_RE.match(v):
                raise ValueError('From email must be a valid email address')
            v = v.lower()
        if k == 'sms_provider' and v not in ('', 'twilio', 'sendivo', 'webhook'):
            raise ValueError('SMS provider must be twilio, sendivo or webhook')
        if k == 'sendivo_base' and v and not v.startswith('https://'):
            raise ValueError('Sendivo API URL must start with https://')
        if k == 'twilio_sid' and v and not v.startswith('AC'):
            raise ValueError('Twilio Account SID starts with "AC"')
        if k == 'business_email' and v and not EMAIL_RE.match(v):
            raise ValueError('Invalid business email')
        if k == 'ai_provider' and v not in ('openai', 'anthropic'):
            raise ValueError('AI provider must be openai or anthropic')
        if k == 'timezone' and v:
            try:
                from zoneinfo import ZoneInfo
                ZoneInfo(v)
            except Exception:
                raise ValueError(f'Unknown timezone: {v}')
        if k == 'name' and not v:
            raise ValueError('Business name cannot be empty')
        sets.append(f'{k}=?')
        vals.append(v)
    if not sets:
        return 0
    c = db()
    mailbox_keys = ('imap_host', 'imap_user', 'smtp_user', 'imap_enabled', 'email_from_address')
    if 'imap_pass=?' in sets or 'smtp_pass=?' in sets:
        sets.append('imap_status=?'); vals.append('')
    if any(f'{k}=?' in sets for k in mailbox_keys) and any(str(vals[sets.index(f'{k}=?')]) != str(g.account[k] or '') for k in mailbox_keys if f'{k}=?' in sets):
        sets += ['imap_last_uid=?', 'imap_uidvalidity=?']
        vals += [0, '']
        if 'imap_status=?' not in sets:
            sets.append('imap_status=?'); vals.append('')
    c.execute(f"UPDATE accounts SET {','.join(sets)} WHERE id=?", vals + [g.account['id']])
    c.commit()
    c.close()
    return len(sets)


@app.patch('/api/settings')
@require_auth
def update_settings():
    try:
        n = save_settings(req_json())
    except ValueError as e:
        return err(str(e))
    return jsonify({'ok': True, 'updated': n})


@app.patch('/api/settings/ai')
@require_auth
def update_ai_settings():
    # Legacy endpoint; accepts the same fields as PATCH /api/settings.
    try:
        save_settings(req_json())
    except ValueError as e:
        return err(str(e))
    return jsonify({'ok': True})


@app.post('/api/settings/test-sms')
@require_auth
def test_sms():
    to = normalize_phone(req_json().get('to', ''))
    if not to:
        return err('Enter a valid phone number')
    sms = get_sms_provider(g.account)
    if not sms:
        return err(NO_PROVIDER)
    try:
        ok, e = sms.send(to, f"Test message from {g.account['name']} via KoldEmail CRM")
    except Exception as ex:
        ok, e = False, str(ex)
    return jsonify({'ok': True}) if ok else err(e or 'Send failed', 502)


@app.get('/api/stats')
@require_auth
def stats():
    aid = g.account['id']
    c = db()
    week = to_iso(now_dt() - timedelta(days=7))

    def one(sql, p):
        return c.execute(sql, p).fetchone()[0]
    out = {
        'contacts': one('SELECT COUNT(*) FROM contacts WHERE account_id=?', (aid,)),
        'contacts_7d': one('SELECT COUNT(*) FROM contacts WHERE account_id=? AND created_at>=?', (aid, week)),
        'conversations': one('SELECT COUNT(*) FROM conversations WHERE account_id=?', (aid,)),
        'unread': one('SELECT COUNT(*) FROM conversations WHERE account_id=? AND unread>0', (aid,)),
        'sent_7d': one("SELECT COUNT(*) FROM messages m JOIN conversations cv ON cv.id=m.conversation_id WHERE cv.account_id=? AND m.direction='outbound' AND m.sent_at>=? AND COALESCE(m.status,'')!='failed'", (aid, week)),
        'received_7d': one("SELECT COUNT(*) FROM messages m JOIN conversations cv ON cv.id=m.conversation_id WHERE cv.account_id=? AND m.direction='inbound' AND m.sent_at>=?", (aid, week)),
        'campaigns_active': one("SELECT COUNT(*) FROM campaigns WHERE account_id=? AND status IN ('sending','scheduled')", (aid,)),
        'workflows_live': one("SELECT COUNT(*) FROM workflows WHERE account_id=? AND status='published'", (aid,)),
        'tasks_open': one('SELECT COUNT(*) FROM tasks WHERE account_id=? AND done=0', (aid,)),
        'dnd': one('SELECT COUNT(*) FROM contacts WHERE account_id=? AND dnd=1', (aid,)),
        'appointments_upcoming': one("SELECT COUNT(*) FROM appointments WHERE account_id=? AND status='confirmed' AND start_at>=?", (aid, now_iso())),
        'pipeline_open_value': one("SELECT COALESCE(SUM(value),0) FROM opportunities WHERE account_id=? AND status='open'", (aid,)),
        'pipeline_open_count': one("SELECT COUNT(*) FROM opportunities WHERE account_id=? AND status='open'", (aid,)),
        'sms_30d': one("SELECT COUNT(*) FROM messages m JOIN conversations cv ON cv.id=m.conversation_id WHERE cv.account_id=? AND m.direction='outbound' AND COALESCE(m.channel,'sms')='sms' AND m.sent_at>=? AND COALESCE(m.status,'')!='failed'", (aid, to_iso(now_dt() - timedelta(days=30)))),
        'email_30d': one("SELECT COUNT(*) FROM messages m JOIN conversations cv ON cv.id=m.conversation_id WHERE cv.account_id=? AND m.direction='outbound' AND m.channel='email' AND m.sent_at>=? AND COALESCE(m.status,'')!='failed'", (aid, to_iso(now_dt() - timedelta(days=30)))),
        'replied_contacts_30d': one("SELECT COUNT(DISTINCT cv.contact_id) FROM messages m JOIN conversations cv ON cv.id=m.conversation_id WHERE cv.account_id=? AND m.direction='inbound' AND m.sent_at>=?", (aid, to_iso(now_dt() - timedelta(days=30)))),
        'messaged_contacts_30d': one("SELECT COUNT(DISTINCT cv.contact_id) FROM messages m JOIN conversations cv ON cv.id=m.conversation_id WHERE cv.account_id=? AND m.direction='outbound' AND m.sent_at>=? AND COALESCE(m.status,'')!='failed'", (aid, to_iso(now_dt() - timedelta(days=30)))),
        'clicks_30d': one('SELECT COUNT(DISTINCT code) FROM link_clicks WHERE account_id=? AND clicked_at>=?', (aid, to_iso(now_dt() - timedelta(days=30)))),
        'won_30d': one("SELECT COALESCE(SUM(value),0) FROM opportunities WHERE account_id=? AND status='won' AND updated_at>=?", (aid, to_iso(now_dt() - timedelta(days=30)))),
    }
    out['reply_rate_30d'] = round(out['replied_contacts_30d'] / out['messaged_contacts_30d'] * 100, 1) if out['messaged_contacts_30d'] else 0
    out['upcoming'] = [dict(r) for r in c.execute(APPT_SELECT + "WHERE a.account_id=? AND a.status='confirmed' AND a.start_at>=? ORDER BY a.start_at LIMIT 8", (aid, now_iso()))]
    out['recent'] = [dict(r) for r in c.execute('SELECT a.*, ct.name AS contact_name, ct.phone AS contact_phone FROM activity_log a JOIN contacts ct ON ct.id=a.contact_id WHERE a.account_id=? ORDER BY a.id DESC LIMIT 15', (aid,))]
    out['tasks'] = [dict(r) for r in c.execute("SELECT t.*, ct.name AS contact_name, ct.phone AS contact_phone FROM tasks t JOIN contacts ct ON ct.id=t.contact_id WHERE t.account_id=? AND t.done=0 ORDER BY (t.due_at=''), t.due_at LIMIT 10", (aid,))]
    c.close()
    return jsonify(out)

# --- Field catalog / merge fields ---


@app.get('/api/fields')
@require_auth
def list_fields():
    """Every field usable in filters, table columns, imports and workflow conditions."""
    c = db()
    cfs = [dict(r, options=jloads(r['options'], [])) for r in get_cf_defs(c, g.account['id'])]
    c.close()
    std = [{'key': k, 'label': l, 'type': t, 'group': 'Contact'} for k, l, t in STD_FIELDS]
    sysf = [{'key': 'tags', 'label': 'Tags', 'type': 'tags', 'group': 'Contact'},
            {'key': 'dnd', 'label': 'DND (Do Not Disturb)', 'type': 'bool', 'group': 'Contact'},
            {'key': 'email_dnd', 'label': 'Email Unsubscribed', 'type': 'bool', 'group': 'Contact'},
            {'key': 'has_appointment', 'label': 'Has Upcoming Appointment', 'type': 'bool', 'group': 'Activity'},
            {'key': 'replied', 'label': 'Has Replied (SMS)', 'type': 'bool', 'group': 'Activity'}]
    sysf += [{'key': k, 'label': l, 'type': 'date', 'group': 'Activity'} for k, l in SYSTEM_DATE_FIELDS.items()]
    sysf += [{'key': 'pipeline', 'label': 'In Pipeline', 'type': 'pipeline', 'group': 'Opportunities'},
             {'key': 'opportunity_stage', 'label': 'Opportunity Stage', 'type': 'stage', 'group': 'Opportunities'},
             {'key': 'opportunity_status', 'label': 'Opportunity Status', 'type': 'opp_status', 'group': 'Opportunities'}]
    custom = [{'key': 'cf.' + r['field_key'], 'label': r['label'], 'type': r['field_type'], 'options': r['options'], 'group': 'Custom Fields'} for r in cfs]
    return jsonify({'fields': std + sysf + custom, 'custom_fields': cfs, 'operators': FILTER_OPERATORS, 'cf_types': CF_TYPES})


@app.get('/api/merge-fields')
@require_auth
def merge_fields():
    c = db()
    groups = merge_field_catalog(c, g.account['id'])
    c.close()
    return jsonify({'groups': groups})


def sms_segments(text):
    if any(ord(ch) > 127 for ch in text):
        return 1 if len(text) <= 70 else -(-len(text) // 67)
    return 1 if len(text) <= 160 else -(-len(text) // 153)


@app.post('/api/merge-fields/preview')
@require_auth
def merge_preview():
    d = req_json()
    text = str(d.get('text', ''))
    c = db()
    contact = None
    if d.get('contact_id'):
        contact = c.execute('SELECT * FROM contacts WHERE id=? AND account_id=?', (d['contact_id'], g.account['id'])).fetchone()
    if contact is None:
        contact = c.execute("SELECT * FROM contacts WHERE account_id=? AND COALESCE(first_name,'')!='' ORDER BY id DESC LIMIT 1", (g.account['id'],)).fetchone()
    ctx = build_merge_context(c, g.account, contact, g.user)
    c.close()
    rendered = render_merge(text, ctx)
    return jsonify({'rendered': rendered, 'contact_name': (contact['name'] or contact['phone']) if contact else '', 'chars': len(rendered), 'segments': sms_segments(rendered)})

# --- Custom fields ---


@app.get('/api/custom-fields')
@require_auth
def list_custom_fields():
    c = db()
    rows = [dict(r, options=jloads(r['options'], [])) for r in get_cf_defs(c, g.account['id'])]
    c.close()
    return jsonify({'custom_fields': rows, 'types': CF_TYPES})


def _opts(v):
    if isinstance(v, str):
        return [o.strip() for o in v.split(',') if o.strip()]
    return [str(o).strip() for o in (v or []) if str(o).strip()]


@app.post('/api/custom-fields')
@require_auth
def create_custom_field():
    d = req_json()
    t = d.get('field_type') or d.get('type') or 'text'
    if t not in CF_TYPES:
        return err(f'Type must be one of: {", ".join(CF_TYPES)}')
    c = db()
    try:
        key = create_cf_def(c, g.account['id'], d.get('label', ''), t, _opts(d.get('options')))
    except ValueError as e:
        c.close()
        return err(str(e))
    c.commit()
    row = c.execute('SELECT * FROM custom_field_defs WHERE account_id=? AND field_key=?', (g.account['id'], key)).fetchone()
    c.close()
    return jsonify({'custom_field': dict(row, options=jloads(row['options'], []))}), 201


@app.patch('/api/custom-fields/<int:fid>')
@require_auth
def update_custom_field(fid):
    d = req_json()
    c = db()
    row = c.execute('SELECT * FROM custom_field_defs WHERE id=? AND account_id=?', (fid, g.account['id'])).fetchone()
    if not row:
        c.close()
        return err('Not found', 404)
    label = str(d.get('label', row['label'])).strip() or row['label']
    t = d.get('field_type', row['field_type'])
    if t not in CF_TYPES:
        c.close()
        return err('Bad type')
    opts = _opts(d['options']) if 'options' in d else jloads(row['options'], [])
    c.execute('UPDATE custom_field_defs SET label=?, field_type=?, options=?, position=? WHERE id=?', (label, t, json.dumps(opts), int(d.get('position', row['position']) or 0), fid))
    c.commit()
    c.close()
    return jsonify({'ok': True})


@app.delete('/api/custom-fields/<int:fid>')
@require_auth
def delete_custom_field(fid):
    c = db()
    row = c.execute('SELECT * FROM custom_field_defs WHERE id=? AND account_id=?', (fid, g.account['id'])).fetchone()
    if not row:
        c.close()
        return err('Not found', 404)
    c.execute('UPDATE contacts SET custom_fields=json_remove(custom_fields, ?) WHERE account_id=? AND json_valid(custom_fields)', (f'$."{row["field_key"]}"', g.account['id']))
    c.execute('DELETE FROM custom_field_defs WHERE id=?', (fid,))
    c.commit()
    c.close()
    return jsonify({'ok': True})

# --- Contacts ---

SORTABLE = set(STD_KEYS) | set(SYSTEM_DATE_FIELDS) | {'id', 'dnd'}


@app.get('/api/contacts')
@require_auth
def list_contacts():
    try:
        conds, match, q = parse_filter_spec(request.args)
        where, params = build_contact_where(g.account['id'], conds, match, q)
    except ValueError as e:
        return err(str(e))
    try:
        page = max(1, int(request.args.get('page', 1)))
        per_page = min(500, max(1, int(request.args.get('per_page', request.args.get('limit', 50)))))
    except ValueError:
        page, per_page = 1, 50
    sort = request.args.get('sort', 'created_at')
    if sort.startswith('cf.') and CF_KEY_RE.match(sort[3:]):
        order = field_sql(sort)
    elif sort in SORTABLE:
        order = f'contacts.{sort}' if sort in ('id', 'dnd') else f"lower(COALESCE(contacts.{sort},''))"
    else:
        order = 'contacts.created_at'
    direction = 'ASC' if request.args.get('dir', 'desc').lower() == 'asc' else 'DESC'
    c = db()
    total = c.execute(f'SELECT COUNT(*) FROM contacts WHERE {where}', params).fetchone()[0]
    rows = c.execute(f'SELECT contacts.* FROM contacts WHERE {where} ORDER BY {order} {direction}, contacts.id {direction} LIMIT ? OFFSET ?',
                     params + [per_page, (page - 1) * per_page]).fetchall()
    tmap = contact_tag_map(c, [r['id'] for r in rows])
    c.close()
    return jsonify({'contacts': [contact_dict(r, tmap[r['id']]) for r in rows], 'total': total, 'page': page, 'per_page': per_page})


def apply_contact_payload(c, account_id, d, existing=None):
    """Shared create/update validation. Returns (cols, custom, tags or None)."""
    cols, _ = contact_columns(d, existing, strict=True)
    if 'dnd' in d:
        cols['dnd'] = 1 if d['dnd'] in (1, True, '1', 'true', 'on') else 0
    if 'email_dnd' in d:
        cols['email_dnd'] = 1 if d['email_dnd'] in (1, True, '1', 'true', 'on') else 0
    custom = clean_custom_values(c, account_id, d.get('custom_fields') or {})
    tags = split_tags(d['tags']) if 'tags' in d else None
    return cols, custom, tags


@app.post('/api/contacts')
@require_auth
def create_contact():
    d = request.get_json(silent=True) or request.form.to_dict()
    aid = g.account['id']
    c = db()
    try:
        cols, custom, tags = apply_contact_payload(c, aid, d)
    except ValueError as e:
        c.close()
        return err(str(e))
    if not (cols.get('phone') or cols.get('email') or cols.get('name')):
        c.close()
        return err('Enter at least a name, phone or email')
    dup = find_duplicate(c, aid, cols.get('phone'), cols.get('email'))
    if dup and not d.get('allow_duplicate'):
        c.close()
        return jsonify({'error': 'A contact with this phone or email already exists', 'duplicate_id': dup['id']}), 409
    cid = insert_contact(c, aid, cols, custom)
    log_activity(c, cid, aid, 'created', 'Contact created')
    added = add_tags(c, aid, cid, tags) if tags else []
    note = d.get('notes')
    if isinstance(note, str) and note.strip():
        c.execute('INSERT INTO notes(contact_id, account_id, body, created_at) VALUES (?, ?, ?, ?)', (cid, aid, note.strip(), now_iso()))
    c.commit()
    c.close()
    trigger_workflows('contact_created', cid, aid)
    for t in added:
        trigger_workflows('tag_added', cid, aid, {'tag': t})
    return jsonify({'id': cid}), 201


@app.get('/api/contacts/<int:contact_id>')
@require_auth
def get_contact(contact_id):
    c = db()
    contact = c.execute('SELECT * FROM contacts WHERE id=? AND account_id=?', (contact_id, g.account['id'])).fetchone()
    if not contact:
        c.close()
        return err('Not found', 404)
    tags = contact_tag_map(c, [contact_id])[contact_id]
    notes = c.execute('SELECT * FROM notes WHERE contact_id=? ORDER BY created_at DESC, id DESC', (contact_id,)).fetchall()
    tasks = c.execute("SELECT * FROM tasks WHERE contact_id=? ORDER BY done, (due_at=''), due_at", (contact_id,)).fetchall()
    activity = c.execute('SELECT * FROM activity_log WHERE contact_id=? ORDER BY id DESC LIMIT 100', (contact_id,)).fetchall()
    conv = c.execute('SELECT * FROM conversations WHERE contact_id=? AND account_id=?', (contact_id, g.account['id'])).fetchone()
    messages = c.execute('SELECT * FROM messages WHERE conversation_id=? ORDER BY sent_at, id', (conv['id'],)).fetchall() if conv else []
    if conv and conv['unread']:
        c.execute('UPDATE conversations SET unread=0 WHERE id=?', (conv['id'],))
        c.commit()
    workflows = c.execute('SELECT we.*, w.name AS workflow_name FROM workflow_enrollments we JOIN workflows w ON w.id=we.workflow_id WHERE we.contact_id=? ORDER BY we.id DESC LIMIT 20', (contact_id,)).fetchall()
    opps = [dict(r) for r in c.execute(OPP_SELECT + 'WHERE o.contact_id=? ORDER BY o.updated_at DESC', (contact_id,))]
    appts = [dict(r) for r in c.execute(APPT_SELECT + 'WHERE a.contact_id=? ORDER BY a.start_at DESC LIMIT 50', (contact_id,))]
    c.close()
    return jsonify({'contact': contact_dict(contact, tags), 'tags': tags, 'notes': [dict(n) for n in notes], 'tasks': [dict(t) for t in tasks],
                    'activity': [dict(a) for a in activity], 'messages': [dict(m) for m in messages], 'conversation_id': conv['id'] if conv else None,
                    'workflows': [dict(w) for w in workflows], 'opportunities': opps, 'appointments': appts})


@app.patch('/api/contacts/<int:contact_id>')
@require_auth
def update_contact(contact_id):
    d = req_json()
    aid = g.account['id']
    c = db()
    contact = c.execute('SELECT * FROM contacts WHERE id=? AND account_id=?', (contact_id, aid)).fetchone()
    if not contact:
        c.close()
        return err('Not found', 404)
    try:
        cols, custom, tags = apply_contact_payload(c, aid, d, contact)
    except ValueError as e:
        c.close()
        return err(str(e))
    if cols.get('phone') and cols['phone'] != contact['phone']:
        dup = c.execute('SELECT id FROM contacts WHERE account_id=? AND phone=? AND id!=?', (aid, cols['phone'], contact_id)).fetchone()
        if dup:
            c.close()
            return jsonify({'error': 'Another contact already has this phone number', 'duplicate_id': dup['id']}), 409
    update_contact_row(c, contact, cols, custom)
    added, removed = [], []
    if tags is not None:
        current = [t['name'] for t in contact_tag_map(c, [contact_id])[contact_id]]
        want = {t.lower() for t in tags}
        removed = remove_tags(c, aid, contact_id, [t for t in current if t.lower() not in want])
        added = add_tags(c, aid, contact_id, tags)
    if 'dnd' in cols and cols['dnd'] != contact['dnd']:
        log_activity(c, contact_id, aid, 'dnd', 'DND ' + ('enabled' if cols['dnd'] else 'disabled'))
        if not cols['dnd']:
            c.execute('DELETE FROM blocked_numbers WHERE account_id=? AND phone=?', (aid, contact['phone']))
        elif contact['phone']:
            sendivo_optout_async(aid, [contact['phone']])
    c.commit()
    c.close()
    for t in added:
        trigger_workflows('tag_added', contact_id, aid, {'tag': t})
    for t in removed:
        trigger_workflows('tag_removed', contact_id, aid, {'tag': t})
    return jsonify({'ok': True})


@app.delete('/api/contacts/<int:contact_id>')
@require_auth
def delete_contact(contact_id):
    c = db()
    n = delete_contacts(c, g.account['id'], [contact_id])
    c.commit()
    c.close()
    return jsonify({'ok': True, 'deleted': n}) if n else err('Not found', 404)


@app.post('/api/contacts/<int:contact_id>/tags')
@require_auth
def contact_add_tags(contact_id):
    aid = g.account['id']
    c = db()
    if not c.execute('SELECT 1 FROM contacts WHERE id=? AND account_id=?', (contact_id, aid)).fetchone():
        c.close()
        return err('Not found', 404)
    added = add_tags(c, aid, contact_id, req_json().get('tags', []))
    c.commit()
    c.close()
    for t in added:
        trigger_workflows('tag_added', contact_id, aid, {'tag': t})
    return jsonify({'ok': True, 'added': added})


@app.delete('/api/contacts/<int:contact_id>/tags/<path:tag>')
@require_auth
def contact_remove_tag(contact_id, tag):
    aid = g.account['id']
    c = db()
    if not c.execute('SELECT 1 FROM contacts WHERE id=? AND account_id=?', (contact_id, aid)).fetchone():
        c.close()
        return err('Not found', 404)
    removed = remove_tags(c, aid, contact_id, [tag])
    c.commit()
    c.close()
    for t in removed:
        trigger_workflows('tag_removed', contact_id, aid, {'tag': t})
    return jsonify({'ok': True, 'removed': removed})


@app.post('/api/contacts/bulk')
@require_auth
def bulk_contacts():
    d = req_json()
    action = d.get('action', '')
    aid = g.account['id']
    c = db()
    try:
        ids = resolve_contact_ids(c, aid, d)
    except ValueError as e:
        c.close()
        return err(str(e))
    if not ids:
        c.close()
        return err('No contacts selected')
    triggers, result = [], {'ok': True, 'count': len(ids)}
    if action == 'delete':
        result['deleted'] = delete_contacts(c, aid, ids)
    elif action in ('add_tag', 'remove_tag'):
        names = split_tags(d.get('tags') or d.get('tag') or '')
        if not names:
            c.close()
            return err('Tag required')
        n = 0
        for cid in ids:
            changed = add_tags(c, aid, cid, names) if action == 'add_tag' else remove_tags(c, aid, cid, names)
            if changed:
                n += 1
                triggers += [('tag_added' if action == 'add_tag' else 'tag_removed', cid, {'tag': t}) for t in changed]
        result['tagged' if action == 'add_tag' else 'untagged'] = n
    elif action == 'dnd':
        v = 1 if d.get('dnd', 1) in (1, True, '1', 'true') else 0
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            c.execute(f"UPDATE contacts SET dnd=?, updated_at=? WHERE account_id=? AND id IN ({','.join('?' * len(chunk))})", [v, now_iso(), aid] + chunk)
        for cid in ids:
            log_activity(c, cid, aid, 'dnd', 'DND ' + ('enabled' if v else 'disabled') + ' (bulk)')
        if v:
            phones = []
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                phones += [r[0] for r in c.execute(f"SELECT phone FROM contacts WHERE account_id=? AND phone<>'' AND id IN ({','.join('?' * len(chunk))})", [aid] + chunk)]
            sendivo_optout_async(aid, phones)
        result['updated'] = len(ids)
    elif action == 'update_field':
        field = str(d.get('field', ''))
        value = d.get('value', '')
        key = field[3:] if field.startswith('cf.') else field
        if key in STD_KEYS:
            try:
                contact_columns({key: value}, strict=True)
            except ValueError as e:
                c.close()
                return err(str(e))
            for cid in ids:
                row = c.execute('SELECT * FROM contacts WHERE id=?', (cid,)).fetchone()
                cols, _ = contact_columns({key: value}, row, strict=True)
                update_contact_row(c, row, cols)
        else:
            custom = clean_custom_values(c, aid, {key: value})
            if not custom:
                c.close()
                return err('Unknown field')
            for cid in ids:
                update_contact_row(c, c.execute('SELECT * FROM contacts WHERE id=?', (cid,)).fetchone(), {}, custom)
        result['updated'] = len(ids)
    elif action == 'send_review_request':
        acct_now, channel = g.account, 'email' if d.get('channel') == 'email' else 'sms'

        def _send_reviews(ids_):
            for cid_ in ids_:
                try:
                    send_review_request(acct_now, cid_, channel)
                except Exception as e:
                    print(f'[REVIEWS] {e}', flush=True)
        threading.Thread(target=_send_reviews, args=(list(ids),), daemon=True).start()
        result['queued'] = len(ids)
        result['_label'] = 'Sent review requests'
    elif action == 'add_to_workflow':
        wf = c.execute('SELECT * FROM workflows WHERE id=? AND account_id=?', (d.get('workflow_id', ''), aid)).fetchone()
        if not wf:
            c.close()
            return err('Workflow not found', 404)
        if wf['status'] != 'published':
            c.close()
            return err('Publish the workflow first')
        enrolled = [e for e in (enroll_contact(c, wf, cid) for cid in ids) if e]
        result['enrolled'] = len(enrolled)
        result['already'] = len(ids) - len(enrolled)
        result['_label'] = f"Added to workflow: {wf['name']}"
    elif action == 'remove_from_workflow':
        wf = c.execute('SELECT * FROM workflows WHERE id=? AND account_id=?', (d.get('workflow_id', ''), aid)).fetchone()
        if not wf:
            c.close()
            return err('Workflow not found', 404)
        n = 0
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            n += c.execute(f"UPDATE workflow_enrollments SET status='stopped', completed_at=? WHERE workflow_id=? AND status='active' AND contact_id IN ({','.join('?' * len(chunk))})",
                           [now_iso(), wf['id']] + chunk).rowcount
        result['removed'] = n
        result['_label'] = f"Removed from workflow: {wf['name']}"
    elif action == 'add_to_pipeline':
        try:
            p = c.execute('SELECT * FROM pipelines WHERE id=? AND account_id=?', (d.get('pipeline_id', ''), aid)).fetchone()
            if not p:
                raise ValueError('Pipeline not found')
            n = 0
            for cid in ids:
                r = upsert_opportunity_for_contact(c, aid, cid, p['id'], d.get('stage_id') or None, '', d.get('value'), d.get('status') or None, source='bulk action')
                triggers += [(t, cid, data) for t, data in r['triggers']]
                n += 1
        except ValueError as e:
            c.rollback()
            c.close()
            return err(str(e))
        result['updated'] = n
        result['_label'] = f"Added to pipeline: {p['name']}"
    else:
        c.close()
        return err('Unknown action')
    label = result.pop('_label', None) or BULK_LABELS.get(action, action)
    if action in ('add_tag', 'remove_tag'):
        label += ': ' + ', '.join(split_tags(d.get('tags') or d.get('tag') or ''))
    elif action == 'update_field':
        label += f": {d.get('field')}"
    elif action == 'dnd':
        label = 'DND ' + ('on' if d.get('dnd', 1) in (1, True, '1', 'true') else 'off')
    ok_n = next((result[k] for k in ('deleted', 'tagged', 'untagged', 'enrolled', 'removed', 'updated') if k in result), len(ids))
    log_bulk(c, aid, action, label, len(ids), ok_n, len(ids) - ok_n)
    c.commit()
    c.close()
    for ttype, cid, data in triggers:
        trigger_workflows(ttype, cid, aid, data, kick=False)
    return jsonify(result)


BULK_LABELS = {'delete': 'Deleted contacts', 'add_tag': 'Added tags', 'remove_tag': 'Removed tags', 'update_field': 'Edited field', 'dnd': 'DND'}


def log_bulk(c, account_id, action, label, total, succeeded, skipped=0, detail=''):
    email = ''
    try:
        email = g.user['email'] if getattr(g, 'user', None) else 'API'
    except RuntimeError:
        pass
    c.execute('INSERT INTO bulk_actions(account_id, user_email, action, label, detail, total, succeeded, skipped, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
              (account_id, email, action, label[:300], detail[:1000], total, succeeded, max(0, skipped), 'completed', now_iso()))


@app.get('/api/bulk-actions')
@require_auth
def list_bulk_actions():
    """GHL-style Bulk Actions history: imports, campaigns and bulk edits, newest first."""
    aid = g.account['id']
    kind = request.args.get('kind', '')
    c = db()
    out = []
    if kind in ('', 'import'):
        for j in c.execute("SELECT * FROM import_jobs WHERE account_id=? AND status NOT IN ('uploaded') ORDER BY created_at DESC LIMIT 200", (aid,)):
            errs = jloads(j['errors'], [])
            out.append({'kind': 'import', 'id': j['id'], 'title': f"Imported {j['filename'] or 'CSV'}", 'status': {'done': 'completed'}.get(j['status'], j['status']),
                        'total': j['total_rows'], 'succeeded': (j['created'] or 0) + (j['updated'] or 0), 'skipped': j['skipped'] or 0, 'failed': 0,
                        'detail': f"{j['created'] or 0} created · {j['updated'] or 0} updated · {j['skipped'] or 0} skipped", 'processed': j['processed'] or 0,
                        'errors': errs[:50], 'user': '', 'created_at': j['created_at'], 'completed_at': j['finished_at']})
    if kind in ('', 'campaign'):
        for cp in c.execute("SELECT cp.*, (SELECT COUNT(*) FROM campaign_contacts cc WHERE cc.campaign_id=cp.id AND cc.status='sent') AS sent_n, "
                            "(SELECT COUNT(*) FROM campaign_contacts cc WHERE cc.campaign_id=cp.id AND cc.status='failed') AS failed_n, "
                            "(SELECT COUNT(*) FROM campaign_contacts cc WHERE cc.campaign_id=cp.id AND cc.status='skipped') AS skipped_n, "
                            "(SELECT COUNT(*) FROM campaign_contacts cc WHERE cc.campaign_id=cp.id) AS total_n "
                            "FROM campaigns cp WHERE cp.account_id=? ORDER BY cp.created_at DESC LIMIT 200", (aid,)):
            ch = 'Email' if cp['channel'] == 'email' else 'SMS'
            out.append({'kind': 'campaign', 'id': cp['id'], 'title': f"{ch} campaign: {cp['name']}", 'status': cp['status'], 'total': cp['total_n'],
                        'succeeded': cp['sent_n'], 'failed': cp['failed_n'], 'skipped': cp['skipped_n'], 'processed': cp['sent_n'] + cp['failed_n'] + cp['skipped_n'],
                        'detail': cp['subject'] if cp['channel'] == 'email' else cp['message'][:140], 'user': '', 'created_at': cp['created_at'],
                        'completed_at': cp['completed_at'], 'scheduled_at': cp['scheduled_at']})
    if kind in ('', 'bulk'):
        for b in c.execute('SELECT * FROM bulk_actions WHERE account_id=? ORDER BY created_at DESC LIMIT 300', (aid,)):
            out.append({'kind': 'bulk', 'id': b['id'], 'action': b['action'], 'title': b['label'], 'status': b['status'], 'total': b['total'], 'succeeded': b['succeeded'],
                        'skipped': b['skipped'], 'failed': 0, 'processed': b['total'], 'detail': b['detail'], 'user': b['user_email'], 'created_at': b['created_at'],
                        'completed_at': b['created_at']})
    c.close()
    out.sort(key=lambda x: x['created_at'] or '', reverse=True)
    return jsonify({'actions': out[:300]})

# --- Notes / tasks ---


def own_contact(c, contact_id):
    return c.execute('SELECT * FROM contacts WHERE id=? AND account_id=?', (contact_id, g.account['id'])).fetchone()


@app.post('/api/contacts/<int:contact_id>/notes')
@require_auth
def add_note(contact_id):
    body = str(req_json().get('body', '')).strip()
    if not body:
        return err('Body required')
    c = db()
    if not own_contact(c, contact_id):
        c.close()
        return err('Not found', 404)
    c.execute('INSERT INTO notes(contact_id, account_id, body, created_at) VALUES (?, ?, ?, ?)', (contact_id, g.account['id'], body, now_iso()))
    log_activity(c, contact_id, g.account['id'], 'note', body[:200])
    c.commit()
    c.close()
    return jsonify({'ok': True}), 201


@app.delete('/api/notes/<int:note_id>')
@require_auth
def delete_note(note_id):
    c = db()
    c.execute('DELETE FROM notes WHERE id=? AND account_id=?', (note_id, g.account['id']))
    c.commit()
    c.close()
    return jsonify({'ok': True})


@app.post('/api/contacts/<int:contact_id>/tasks')
@require_auth
def add_task(contact_id):
    d = req_json()
    title = str(d.get('title', '')).strip()
    if not title:
        return err('Title required')
    c = db()
    if not own_contact(c, contact_id):
        c.close()
        return err('Not found', 404)
    c.execute('INSERT INTO tasks(contact_id, account_id, title, due_at, created_at) VALUES (?, ?, ?, ?, ?)', (contact_id, g.account['id'], title, str(d.get('due_at', '') or ''), now_iso()))
    log_activity(c, contact_id, g.account['id'], 'task', title[:200])
    c.commit()
    c.close()
    return jsonify({'ok': True}), 201


@app.post('/api/tasks/<int:task_id>/done')
@require_auth
def complete_task(task_id):
    done = 0 if req_json().get('done') in (0, False, '0') else 1
    c = db()
    c.execute('UPDATE tasks SET done=? WHERE id=? AND account_id=?', (done, task_id, g.account['id']))
    c.commit()
    c.close()
    return jsonify({'ok': True})


@app.delete('/api/tasks/<int:task_id>')
@require_auth
def delete_task(task_id):
    c = db()
    c.execute('DELETE FROM tasks WHERE id=? AND account_id=?', (task_id, g.account['id']))
    c.commit()
    c.close()
    return jsonify({'ok': True})

# --- Import / export ---


@app.get('/api/contacts/export')
@require_auth
def export_contacts():
    aid = g.account['id']
    try:
        if request.args.get('ids'):
            ids = [int(x) for x in request.args['ids'].split(',') if x.strip().isdigit()]
            where = f"contacts.account_id=? AND contacts.id IN ({','.join('?' * len(ids))})" if ids else 'contacts.account_id=? AND 0'
            params = [aid] + ids
        else:
            conds, match, q = parse_filter_spec(request.args)
            where, params = build_contact_where(aid, conds, match, q)
    except ValueError as e:
        return err(str(e))
    c = db()
    cfs = get_cf_defs(c, aid)
    rows = c.execute(f'SELECT contacts.* FROM contacts WHERE {where} ORDER BY contacts.created_at DESC', params).fetchall()
    tmap = contact_tag_map(c, [r['id'] for r in rows])
    c.close()
    out = io.StringIO()
    out.write('\ufeff')  # Excel-friendly UTF-8
    w = csv.writer(out)
    std = [k for k in STD_KEYS if k != 'name']
    w.writerow(['Contact ID'] + [STD_LABELS[k] for k in std] + ['Full Name', 'Tags', 'DND', 'Date Created', 'Date Updated', 'Last Activity'] + [r['label'] for r in cfs])
    for r in rows:
        cf = jloads(r['custom_fields'], {})
        w.writerow([r['id']] + [r[k] or '' for k in std] + [r['name'] or '', ', '.join(t['name'] for t in tmap[r['id']]), 'Yes' if r['dnd'] else 'No',
                                                             r['created_at'] or '', r['updated_at'] or '', r['last_activity_at'] or ''] + [cf.get(d['field_key'], '') for d in cfs])
    fname = f"contacts-{datetime.now().strftime('%Y%m%d-%H%M')}.csv"
    return Response(out.getvalue(), mimetype='text/csv', headers={'Content-Disposition': f'attachment; filename={fname}'})


@app.post('/api/contacts/import/preview')
@require_auth
def import_preview():
    f = request.files.get('file')
    if not f or not f.filename:
        return err('Choose a CSV file')
    if not f.filename.lower().endswith(('.csv', '.txt', '.tsv')):
        return err('Upload a .csv file (in Excel or Google Sheets: File → Download → CSV)')
    text = decode_upload(f.stream.read())
    delimiter, headers, rows = read_csv_text(text)
    if not headers:
        return err('The file is empty')
    if not rows:
        return err('The file has a header row but no contacts')
    job_id = secrets.token_hex(10)
    with open(os.path.join(IMPORT_DIR, f'{job_id}.csv'), 'w', encoding='utf-8', newline='') as fh:
        fh.write(text)
    c = db()
    c.execute('INSERT INTO import_jobs(id, account_id, filename, delimiter, headers, total_rows, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)',
              (job_id, g.account['id'], f.filename[:200], delimiter, json.dumps(headers), len(rows), now_iso()))
    c.commit()
    mapping = suggest_mapping(headers, get_cf_defs(c, g.account['id']))
    c.close()
    samples = {h: [str(r[i]).strip() for r in rows[:8] if i < len(r) and str(r[i]).strip()][:3] for i, h in enumerate(headers)}
    return jsonify({'import_id': job_id, 'filename': f.filename, 'headers': headers, 'samples': samples, 'total_rows': len(rows), 'suggested_mapping': mapping})


@app.post('/api/contacts/import/<job_id>/start')
@require_auth
def import_start(job_id):
    d = req_json()
    aid = g.account['id']
    c = db()
    job = c.execute('SELECT * FROM import_jobs WHERE id=? AND account_id=?', (job_id, aid)).fetchone()
    if not job:
        c.close()
        return err('Import not found — upload the file again', 404)
    if job['status'] != 'uploaded':
        c.close()
        return err('This import was already started')
    headers = jloads(job['headers'], [])
    raw_map = d.get('mapping') or {}
    valid_std = set(STD_KEYS) | {'tags', 'notes', 'dnd'}
    cf_keys = {r['field_key'] for r in get_cf_defs(c, aid)}
    mapping, new_fields = {}, []
    for h in headers:
        t = str(raw_map.get(h) or '').strip()
        if t.startswith('new:'):
            new_fields.append((h, t[4:]))
            mapping[h] = t
        elif t in valid_std or (t.startswith('cf:') and t[3:] in cf_keys):
            mapping[h] = t
    targets = [t for t in mapping.values() if not t.startswith('new:')]
    if not any(t in ('phone', 'email') for t in targets):
        c.close()
        return err('Map at least one column to Phone or Email')
    dups = sorted({t for t in targets if targets.count(t) > 1 and t not in ('tags', 'notes')})
    if dups:
        c.close()
        return err('Each field can only be mapped once: ' + ', '.join(dups))
    for h, spec in new_fields:
        ftype = 'text'
        if '|' in spec:
            spec, ftype = spec.rsplit('|', 1)
        key = create_cf_def(c, aid, spec.strip() or h, ftype if ftype in CF_TYPES else 'text')
        mapping[h] = 'cf:' + key
    mode = d.get('duplicate_mode', 'update')
    if mode not in ('update', 'skip', 'create'):
        mode = 'update'
    opts = {'mapping': mapping, 'tags': split_tags(d.get('tags', [])), 'duplicate_mode': mode,
            'trigger_workflows': bool(d.get('trigger_workflows')), 'source': str(d.get('source') or 'csv-import')}
    c.execute("UPDATE import_jobs SET status='running', options=? WHERE id=?", (json.dumps(opts), job_id))
    c.commit()
    c.close()
    threading.Thread(target=run_import_job, args=(job_id,), daemon=True).start()
    return jsonify({'ok': True, 'import_id': job_id})


@app.get('/api/contacts/import/<job_id>')
@require_auth
def import_status(job_id):
    c = db()
    job = c.execute('SELECT * FROM import_jobs WHERE id=? AND account_id=?', (job_id, g.account['id'])).fetchone()
    c.close()
    if not job:
        return err('Not found', 404)
    j = dict(job)
    j['errors'] = jloads(j['errors'], [])
    j['headers'] = jloads(j['headers'], [])
    j.pop('options', None)
    return jsonify(j)


@app.get('/api/contacts/imports')
@require_auth
def import_history():
    c = db()
    rows = c.execute("SELECT id, filename, total_rows, status, processed, created, updated, skipped, created_at, finished_at FROM import_jobs WHERE account_id=? AND status!='uploaded' ORDER BY created_at DESC LIMIT 20", (g.account['id'],)).fetchall()
    c.close()
    return jsonify({'imports': [dict(r) for r in rows]})


@app.post('/api/contacts/import')
@require_auth
def import_contacts_simple():
    """One-shot import (auto-mapped columns, synchronous). Kept for API compatibility."""
    f = request.files.get('file')
    if not f or not f.filename:
        return err('No file')
    text = decode_upload(f.stream.read())
    delimiter, headers, rows = read_csv_text(text)
    if not rows:
        return err('No rows found')
    c = db()
    mapping = {h: t for h, t in suggest_mapping(headers, get_cf_defs(c, g.account['id'])).items() if t}
    if not any(t in ('phone', 'email') for t in mapping.values()):
        c.close()
        return err('Could not find a phone or email column')
    job_id = secrets.token_hex(10)
    with open(os.path.join(IMPORT_DIR, f'{job_id}.csv'), 'w', encoding='utf-8', newline='') as fh:
        fh.write(text)
    c.execute('INSERT INTO import_jobs(id, account_id, filename, delimiter, headers, total_rows, status, options, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
              (job_id, g.account['id'], f.filename[:200], delimiter, json.dumps(headers), len(rows), 'running',
               json.dumps({'mapping': mapping, 'duplicate_mode': 'update', 'source': 'csv-import'}), now_iso()))
    c.commit()
    c.close()
    run_import_job(job_id)
    c = db()
    job = c.execute('SELECT * FROM import_jobs WHERE id=?', (job_id,)).fetchone()
    c.close()
    return jsonify({'imported': job['created'] + job['updated'], 'created': job['created'], 'updated': job['updated'], 'skipped': job['skipped'],
                    'errors': jloads(job['errors'], [])[:50]}), 201

# --- Tags ---


@app.get('/api/tags')
@require_auth
def list_tags():
    c = db()
    rows = c.execute('SELECT t.*, COUNT(ct.contact_id) AS contact_count FROM tags t LEFT JOIN contact_tags ct ON ct.tag_id=t.id WHERE t.account_id=? GROUP BY t.id ORDER BY lower(t.name)', (g.account['id'],)).fetchall()
    c.close()
    return jsonify({'tags': [dict(r) for r in rows]})


@app.post('/api/tags')
@require_auth
def create_tag():
    d = req_json()
    name = str(d.get('name', '')).strip()[:100]
    if not name:
        return err('Name required')
    color = d.get('color') if re.fullmatch(r'#[0-9a-fA-F]{6}', str(d.get('color', ''))) else '#8c72f5'
    c = db()
    if c.execute('SELECT 1 FROM tags WHERE account_id=? AND lower(name)=lower(?)', (g.account['id'], name)).fetchone():
        c.close()
        return err('Tag already exists', 409)
    c.execute('INSERT INTO tags(account_id, name, color, created_at) VALUES (?, ?, ?, ?)', (g.account['id'], name, color, now_iso()))
    c.commit()
    c.close()
    return jsonify({'ok': True}), 201


@app.patch('/api/tags/<int:tag_id>')
@require_auth
def update_tag(tag_id):
    d = req_json()
    aid = g.account['id']
    c = db()
    tag = c.execute('SELECT * FROM tags WHERE id=? AND account_id=?', (tag_id, aid)).fetchone()
    if not tag:
        c.close()
        return err('Not found', 404)
    name = str(d.get('name', tag['name'])).strip()[:100] or tag['name']
    color = d.get('color') if re.fullmatch(r'#[0-9a-fA-F]{6}', str(d.get('color', ''))) else tag['color']
    if name.lower() != tag['name'].lower() and c.execute('SELECT 1 FROM tags WHERE account_id=? AND lower(name)=lower(?) AND id!=?', (aid, name, tag_id)).fetchone():
        c.close()
        return err('A tag with that name already exists', 409)
    c.execute('UPDATE tags SET name=?, color=? WHERE id=?', (name, color, tag_id))
    sync_tag_text(c, aid, [r[0] for r in c.execute('SELECT contact_id FROM contact_tags WHERE tag_id=?', (tag_id,))])
    c.commit()
    c.close()
    return jsonify({'ok': True})


@app.delete('/api/tags/<int:tag_id>')
@require_auth
def delete_tag(tag_id):
    aid = g.account['id']
    c = db()
    if not c.execute('SELECT 1 FROM tags WHERE id=? AND account_id=?', (tag_id, aid)).fetchone():
        c.close()
        return err('Not found', 404)
    ids = [r[0] for r in c.execute('SELECT contact_id FROM contact_tags WHERE tag_id=?', (tag_id,))]
    c.execute('DELETE FROM contact_tags WHERE tag_id=?', (tag_id,))
    c.execute('DELETE FROM tags WHERE id=?', (tag_id,))
    sync_tag_text(c, aid, ids)
    c.commit()
    c.close()
    return jsonify({'ok': True})

# --- Smart lists ---


def smart_list_spec(raw):
    f = jloads(raw, {}) if isinstance(raw, str) else raw
    if isinstance(f, list):
        f = {'conditions': f}
    if not isinstance(f, dict):
        f = {}
    return {'conditions': list(f.get('conditions') or []) + legacy_conditions(f), 'match': f.get('match') or 'all', 'q': f.get('q') or '',
            'columns': f.get('columns') or [], 'sort': f.get('sort') or '', 'dir': f.get('dir') or ''}


@app.get('/api/smart-lists')
@require_auth
def list_smart_lists():
    c = db()
    rows = c.execute('SELECT * FROM smart_lists WHERE account_id=? ORDER BY created_at', (g.account['id'],)).fetchall()
    out = []
    for r in rows:
        spec = smart_list_spec(r['filters'])
        try:
            where, params = build_contact_where(g.account['id'], spec['conditions'], spec['match'], spec['q'])
            count = c.execute(f'SELECT COUNT(*) FROM contacts WHERE {where}', params).fetchone()[0]
        except ValueError:
            count = 0
        out.append({'id': r['id'], 'name': r['name'], 'filters': spec, 'contact_count': count, 'created_at': r['created_at']})
    c.close()
    return jsonify({'smart_lists': out})


@app.post('/api/smart-lists')
@require_auth
def create_smart_list():
    d = req_json()
    name = str(d.get('name', '')).strip()
    if not name:
        return err('Name required')
    spec = smart_list_spec(d.get('filters', {}))
    try:
        build_contact_where(g.account['id'], spec['conditions'], spec['match'], spec['q'])
    except ValueError as e:
        return err(str(e))
    sid = secrets.token_hex(8)
    c = db()
    c.execute('INSERT INTO smart_lists(id, account_id, name, filters, created_at) VALUES (?, ?, ?, ?, ?)', (sid, g.account['id'], name, json.dumps(spec), now_iso()))
    c.commit()
    c.close()
    return jsonify({'id': sid}), 201


@app.patch('/api/smart-lists/<list_id>')
@require_auth
def update_smart_list(list_id):
    d = req_json()
    c = db()
    row = c.execute('SELECT * FROM smart_lists WHERE id=? AND account_id=?', (list_id, g.account['id'])).fetchone()
    if not row:
        c.close()
        return err('Not found', 404)
    name = str(d.get('name', row['name'])).strip() or row['name']
    spec = smart_list_spec(d['filters'] if 'filters' in d else row['filters'])
    try:
        build_contact_where(g.account['id'], spec['conditions'], spec['match'], spec['q'])
    except ValueError as e:
        c.close()
        return err(str(e))
    c.execute('UPDATE smart_lists SET name=?, filters=? WHERE id=?', (name, json.dumps(spec), list_id))
    c.commit()
    c.close()
    return jsonify({'ok': True})


@app.delete('/api/smart-lists/<list_id>')
@require_auth
def delete_smart_list(list_id):
    c = db()
    c.execute('DELETE FROM smart_lists WHERE id=? AND account_id=?', (list_id, g.account['id']))
    c.commit()
    c.close()
    return jsonify({'ok': True})

# --- SMS templates ---


@app.get('/api/templates')
@require_auth
def list_templates():
    c = db()
    rows = c.execute('SELECT * FROM templates WHERE account_id=? ORDER BY lower(name)', (g.account['id'],)).fetchall()
    c.close()
    return jsonify({'templates': [dict(r) for r in rows]})


@app.post('/api/templates')
@require_auth
def create_template():
    d = req_json()
    name, body = str(d.get('name', '')).strip(), str(d.get('body', '')).strip()
    if not name or not body:
        return err('Name and message required')
    c = db()
    tid = c.execute('INSERT INTO templates(account_id, name, body, created_at, updated_at) VALUES (?, ?, ?, ?, ?)', (g.account['id'], name, body, now_iso(), now_iso())).lastrowid
    c.commit()
    c.close()
    return jsonify({'ok': True, 'id': tid}), 201


@app.patch('/api/templates/<int:template_id>')
@require_auth
def update_template(template_id):
    d = req_json()
    name, body = str(d.get('name', '')).strip(), str(d.get('body', '')).strip()
    if not name or not body:
        return err('Name and message required')
    c = db()
    c.execute('UPDATE templates SET name=?, body=?, updated_at=? WHERE id=? AND account_id=?', (name, body, now_iso(), template_id, g.account['id']))
    c.commit()
    c.close()
    return jsonify({'ok': True})


@app.delete('/api/templates/<int:template_id>')
@require_auth
def delete_template(template_id):
    c = db()
    c.execute('DELETE FROM templates WHERE id=? AND account_id=?', (template_id, g.account['id']))
    c.commit()
    c.close()
    return jsonify({'ok': True})

# --- Campaigns ---


def campaign_row(c, r):
    d = dict(r)
    s = c.execute("SELECT COUNT(*) t, SUM(status='sent') s, SUM(status='failed') f, SUM(status='pending') p, SUM(status='skipped') k FROM campaign_contacts WHERE campaign_id=?", (r['id'],)).fetchone()
    d.update({'total': s['t'] or 0, 'sent': s['s'] or 0, 'failed': s['f'] or 0, 'pending': s['p'] or 0, 'skipped': s['k'] or 0})
    d['replied'] = c.execute('''SELECT COUNT(DISTINCT cc.contact_id) FROM campaign_contacts cc JOIN conversations cv ON cv.contact_id=cc.contact_id AND cv.account_id=?
                                JOIN messages m ON m.conversation_id=cv.id AND m.direction='inbound' WHERE cc.campaign_id=? AND cc.status='sent' AND m.sent_at>=cc.sent_at''',
                             (r['account_id'], r['id'])).fetchone()[0]
    d['reply_rate'] = round(d['replied'] / d['sent'] * 100, 1) if d['sent'] else 0
    d['opened'] = c.execute("SELECT COUNT(*) FROM campaign_contacts cc JOIN messages m ON m.id=cc.message_id WHERE cc.campaign_id=? AND COALESCE(m.opened_at,'')!=''", (r['id'],)).fetchone()[0]
    d['open_rate'] = round(d['opened'] / d['sent'] * 100, 1) if d['sent'] else 0
    d['clicked'] = c.execute("SELECT COUNT(DISTINCT contact_id) FROM short_links WHERE campaign_id=? AND first_clicked_at<>''", (r['id'],)).fetchone()[0]
    d['click_rate'] = round(d['clicked'] / d['sent'] * 100, 1) if d['sent'] else 0
    return d


@app.get('/api/campaigns')
@require_auth
def list_campaigns():
    c = db()
    rows = c.execute('SELECT * FROM campaigns WHERE account_id=? ORDER BY created_at DESC LIMIT 200', (g.account['id'],)).fetchall()
    out = [campaign_row(c, r) for r in rows]
    c.close()
    return jsonify({'campaigns': out})


@app.post('/api/campaigns')
@require_auth
def create_campaign():
    d = req_json()
    aid = g.account['id']
    name, message = str(d.get('name', '')).strip(), str(d.get('message', '')).strip()
    channel = 'email' if d.get('channel') == 'email' else 'sms'
    subject = str(d.get('subject', '') or '').strip()
    if not name or not message:
        return err('Name and message required')
    if channel == 'email' and not subject:
        return err('Email campaigns need a subject line')
    try:
        drip_size = max(0, int(d.get('drip_size') or 0))
        drip_interval = max(0, int(d.get('drip_interval') or 0))
    except (TypeError, ValueError):
        return err('Drip values must be whole numbers')
    if (drip_size > 0) != (drip_interval > 0):
        return err('Drip mode needs both a batch size and minutes between batches')
    c = db()
    audience = d.get('audience') or {}
    try:
        if d.get('contact_ids') or d.get('select_all'):
            ids = resolve_contact_ids(c, aid, d)
        elif audience.get('type') == 'all':
            ids = [r[0] for r in c.execute('SELECT id FROM contacts WHERE account_id=? ORDER BY id', (aid,))]
        elif audience.get('type') == 'tag':
            ids = resolve_contact_ids(c, aid, {'select_all': True, 'filters': [{'field': 'tags', 'operator': 'has_tag', 'value': audience.get('tag', '')}]})
        elif audience.get('type') == 'smart_list':
            sl = c.execute('SELECT * FROM smart_lists WHERE id=? AND account_id=?', (audience.get('smart_list_id', ''), aid)).fetchone()
            if not sl:
                raise ValueError('Smart list not found')
            spec = smart_list_spec(sl['filters'])
            ids = resolve_contact_ids(c, aid, {'select_all': True, 'filters': spec['conditions'], 'match': spec['match'], 'q': spec['q']})
        elif audience.get('type') == 'filters':
            ids = resolve_contact_ids(c, aid, dict(audience, select_all=True))
        else:
            ids = []
    except ValueError as e:
        c.close()
        return err(str(e))
    ids = list(dict.fromkeys(ids))
    if not ids:
        c.close()
        return err('No recipients — choose contacts, a tag or a smart list that has contacts')
    cid = secrets.token_hex(8)
    c.execute('INSERT INTO campaigns(id, account_id, name, message, status, drip_size, drip_interval, total_count, channel, subject, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
              (cid, aid, name, message, 'draft', drip_size, drip_interval, len(ids), channel, subject, now_iso()))
    c.executemany('INSERT INTO campaign_contacts(campaign_id, contact_id) VALUES (?, ?)', [(cid, i) for i in ids])
    c.commit()
    c.close()
    return jsonify({'id': cid, 'recipients': len(ids)}), 201


def own_campaign(c, campaign_id):
    return c.execute('SELECT * FROM campaigns WHERE id=? AND account_id=?', (campaign_id, g.account['id'])).fetchone()


@app.patch('/api/campaigns/<campaign_id>')
@require_auth
def update_campaign(campaign_id):
    d = req_json()
    c = db()
    camp = own_campaign(c, campaign_id)
    if not camp:
        c.close()
        return err('Not found', 404)
    if camp['status'] not in ('draft', 'scheduled', 'paused'):
        c.close()
        return err('Only draft, scheduled or paused campaigns can be edited')
    name = str(d.get('name', camp['name'])).strip() or camp['name']
    message = str(d.get('message', camp['message'])).strip() or camp['message']
    try:
        ds = max(0, int(d.get('drip_size', camp['drip_size']) or 0))
        di = max(0, int(d.get('drip_interval', camp['drip_interval']) or 0))
    except (TypeError, ValueError):
        c.close()
        return err('Drip values must be whole numbers')
    subject = str(d.get('subject', camp['subject']) or '').strip()
    c.execute('UPDATE campaigns SET name=?, message=?, drip_size=?, drip_interval=?, subject=? WHERE id=?', (name, message, ds, di, subject, campaign_id))
    c.commit()
    c.close()
    return jsonify({'ok': True})


@app.post('/api/campaigns/<campaign_id>/send')
@require_auth
def send_campaign(campaign_id):
    c = db()
    camp = own_campaign(c, campaign_id)
    if not camp:
        c.close()
        return err('Not found', 404)
    if (camp['channel'] or 'sms') == 'sms' and not get_sms_provider(g.account):
        c.close()
        return err(NO_PROVIDER, 503)
    if camp['status'] not in ('draft', 'scheduled', 'paused'):
        c.close()
        return err(f"Campaign is already {camp['status']}")
    c.execute("UPDATE campaigns SET status='sending', started_at=COALESCE(NULLIF(started_at,''), ?), next_batch_at='' WHERE id=?", (now_iso(), campaign_id))
    c.commit()
    pending = c.execute("SELECT COUNT(*) FROM campaign_contacts WHERE campaign_id=? AND status='pending'", (campaign_id,)).fetchone()[0]
    c.close()
    _campaign_wake.set()
    return jsonify({'ok': True, 'queued': pending, 'sent': 0})


@app.post('/api/campaigns/<campaign_id>/schedule')
@require_auth
def schedule_campaign(campaign_id):
    dt = parse_iso(req_json().get('scheduled_at', ''))
    if not dt:
        return err('Pick a valid date and time')
    if dt < now_dt() - timedelta(minutes=1):
        return err('That time is in the past')
    c = db()
    camp = own_campaign(c, campaign_id)
    if not camp or camp['status'] not in ('draft', 'scheduled', 'paused'):
        c.close()
        return err('Campaign not found or already sending', 404)
    c.execute("UPDATE campaigns SET status='scheduled', scheduled_at=? WHERE id=?", (to_iso(dt), campaign_id))
    c.commit()
    c.close()
    return jsonify({'ok': True, 'scheduled_at': to_iso(dt)})


@app.post('/api/campaigns/<campaign_id>/pause')
@require_auth
def pause_campaign(campaign_id):
    c = db()
    n = c.execute("UPDATE campaigns SET status='paused' WHERE id=? AND account_id=? AND status IN ('sending','scheduled')", (campaign_id, g.account['id'])).rowcount
    c.commit()
    c.close()
    return jsonify({'ok': True}) if n else err('Campaign is not sending or scheduled')


@app.delete('/api/campaigns/<campaign_id>')
@require_auth
def delete_campaign(campaign_id):
    c = db()
    camp = own_campaign(c, campaign_id)
    if not camp:
        c.close()
        return err('Not found', 404)
    if camp['status'] == 'sending':
        c.close()
        return err('Pause the campaign before deleting it')
    c.execute('DELETE FROM campaign_contacts WHERE campaign_id=?', (campaign_id,))
    c.execute('DELETE FROM campaigns WHERE id=?', (campaign_id,))
    c.commit()
    c.close()
    return jsonify({'ok': True})


@app.get('/api/campaigns/<campaign_id>/analytics')
@require_auth
def campaign_analytics(campaign_id):
    c = db()
    camp = own_campaign(c, campaign_id)
    if not camp:
        c.close()
        return err('Not found', 404)
    d = campaign_row(c, camp)
    d['failures'] = [dict(r) for r in c.execute("SELECT cc.status, cc.error, ct.id AS contact_id, ct.name, ct.phone FROM campaign_contacts cc JOIN contacts ct ON ct.id=cc.contact_id WHERE cc.campaign_id=? AND cc.status IN ('failed','skipped') LIMIT 200", (campaign_id,))]
    c.close()
    return jsonify(d)

# --- Conversations ---


@app.get('/api/conversations')
@require_auth
def list_conversations():
    q = request.args.get('q', '').strip()
    sql = ('SELECT cv.*, ct.name, ct.phone, ct.first_name, ct.last_name, ct.dnd FROM conversations cv JOIN contacts ct ON ct.id=cv.contact_id WHERE cv.account_id=?')
    params = [g.account['id']]
    if q:
        sql += " AND (ct.name LIKE ? ESCAPE '\\' OR ct.phone LIKE ? ESCAPE '\\' OR cv.last_message LIKE ? ESCAPE '\\')"
        params += [f'%{_like(q)}%'] * 3
    if request.args.get('filter') == 'unread':
        sql += ' AND cv.unread>0'
    sql += ' ORDER BY cv.last_at DESC LIMIT 300'
    c = db()
    rows = c.execute(sql, params).fetchall()
    c.close()
    return jsonify({'conversations': [dict(r) for r in rows]})


@app.get('/api/conversations/<int:conv_id>')
@require_auth
def get_conversation(conv_id):
    c = db()
    conv = c.execute('SELECT cv.*, ct.name, ct.phone, ct.dnd, ct.email, ct.email_dnd FROM conversations cv JOIN contacts ct ON ct.id=cv.contact_id WHERE cv.id=? AND cv.account_id=?', (conv_id, g.account['id'])).fetchone()
    if not conv:
        c.close()
        return err('Not found', 404)
    msgs = c.execute('SELECT * FROM messages WHERE conversation_id=? ORDER BY sent_at, id', (conv_id,)).fetchall()
    c.execute('UPDATE conversations SET unread=0 WHERE id=?', (conv_id,))
    c.commit()
    c.close()
    return jsonify({'conversation': dict(conv), 'messages': [dict(m) for m in msgs]})


@app.post('/api/conversations/<int:conv_id>/reply')
@require_auth
def reply_conversation(conv_id):
    d = req_json()
    body = str(d.get('body', '')).strip()
    if not body:
        return err('Message is empty')
    c = db()
    conv = c.execute('SELECT * FROM conversations WHERE id=? AND account_id=?', (conv_id, g.account['id'])).fetchone()
    last_email = c.execute("SELECT subject, provider_id FROM messages WHERE conversation_id=? AND channel='email' AND provider_id<>'' ORDER BY id DESC LIMIT 1", (conv_id,)).fetchone() if conv else None
    c.close()
    if not conv:
        return err('Not found', 404)
    if d.get('channel') == 'email':
        subject = str(d.get('subject') or '').strip()
        if not subject and last_email:
            subject = last_email['subject'] if last_email['subject'].lower().startswith('re:') else f"Re: {last_email['subject']}"
        if not subject:
            return err('Add a subject line')
        hdrs = {'In-Reply-To': last_email['provider_id'], 'References': last_email['provider_id']} if last_email else None
        r = deliver_email(g.account, conv['contact_id'], subject, body, user=g.user, extra_headers=hdrs, footer=False)
        if not r['ok']:
            return err(r['error'], 400 if r.get('skipped') else 502)
        return jsonify({'ok': True, 'body': r['body']})
    r = deliver_sms(g.account, conv['contact_id'], body, user=g.user)
    if not r['ok']:
        return err(r['error'], 400 if r.get('skipped') else 502)
    return jsonify({'ok': True, 'body': r['body']})


@app.post('/api/contacts/<int:contact_id>/sms')
@require_auth
def sms_contact(contact_id):
    body = str(req_json().get('body', '')).strip()
    if not body:
        return err('Message is empty')
    c = db()
    ok = own_contact(c, contact_id)
    c.close()
    if not ok:
        return err('Not found', 404)
    r = deliver_sms(g.account, contact_id, body, user=g.user)
    if not r['ok']:
        return err(r['error'], 400 if r.get('skipped') else 502)
    return jsonify({'ok': True, 'body': r['body']})

# --- Forms ---


@app.get('/api/forms')
@require_auth
def list_forms():
    c = db()
    rows = c.execute("SELECT f.*, (SELECT COUNT(*) FROM activity_log al WHERE al.account_id=f.account_id AND al.type='form' AND al.detail='Submitted form: ' || f.name) AS submissions FROM forms f WHERE f.account_id=? ORDER BY f.created_at DESC", (g.account['id'],)).fetchall()
    c.close()
    base = base_url()
    return jsonify({'forms': [{**dict(r), 'url': f'{base}/api/forms/{r["form_key"]}/submit'} for r in rows]})


@app.post('/api/forms')
@require_auth
def create_form():
    d = req_json()
    name = str(d.get('name', '')).strip()
    if not name:
        return err('Name required')
    form_key = secrets.token_urlsafe(8)
    ar = str(d.get('auto_reply', '') or '').strip()
    c = db()
    c.execute('INSERT INTO forms(account_id, form_key, name, auto_reply, auto_reply_enabled, created_at) VALUES (?, ?, ?, ?, ?, ?)',
              (g.account['id'], form_key, name, ar, 1 if ar else 0, now_iso()))
    c.commit()
    c.close()
    return jsonify({'form_key': form_key, 'url': f'{base_url()}/api/forms/{form_key}/submit'}), 201


@app.patch('/api/forms/<form_key>')
@require_auth
def update_form(form_key):
    d = req_json()
    c = db()
    f = c.execute('SELECT * FROM forms WHERE form_key=? AND account_id=?', (form_key, g.account['id'])).fetchone()
    if not f:
        c.close()
        return err('Not found', 404)
    name = str(d.get('name', f['name'])).strip() or f['name']
    ar = str(d.get('auto_reply', f['auto_reply']) or '').strip()
    c.execute('UPDATE forms SET name=?, auto_reply=?, auto_reply_enabled=? WHERE id=?', (name, ar, 1 if ar else 0, f['id']))
    c.commit()
    c.close()
    return jsonify({'ok': True})


@app.delete('/api/forms/<form_key>')
@require_auth
def delete_form(form_key):
    c = db()
    c.execute('DELETE FROM forms WHERE form_key=? AND account_id=?', (form_key, g.account['id']))
    c.commit()
    c.close()
    return jsonify({'ok': True})


FORM_ALIASES = {'full_name': 'name', 'fullname': 'name', 'phone_number': 'phone', 'phonenumber': 'phone', 'mobile': 'phone', 'email_address': 'email',
                'company': 'company_name', 'address': 'address1', 'street': 'address1', 'zip': 'postal_code', 'zipcode': 'postal_code',
                'zip_code': 'postal_code', 'firstname': 'first_name', 'lastname': 'last_name', 'first': 'first_name', 'last': 'last_name'}


def _cors(resp):
    resp.headers['Access-Control-Allow-Origin'] = '*'
    resp.headers['Access-Control-Allow-Methods'] = 'POST, OPTIONS'
    resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
    return resp


@app.route('/api/forms/<form_key>/submit', methods=['POST', 'OPTIONS'])
def form_submit(form_key):
    if request.method == 'OPTIONS':
        return _cors(Response('', 204))
    c = db()
    form = c.execute('SELECT f.*, a.auto_reply AS acct_auto_reply, a.auto_reply_enabled AS acct_auto_reply_enabled FROM forms f JOIN accounts a ON a.id=f.account_id WHERE f.form_key=? AND a.active=1', (form_key,)).fetchone()
    if not form:
        c.close()
        return _cors(jsonify({'error': 'Form not found'})), 404
    aid = form['account_id']
    raw = request.get_json(silent=True) if request.is_json else None
    d = raw if isinstance(raw, dict) else request.form.to_dict()
    vals, extras, custom_raw = {}, [], {}
    cf_keys = {r['field_key'] for r in get_cf_defs(c, aid)}
    message = str(d.get('message') or d.get('body') or '').strip()
    for k, v in d.items():
        kk = FORM_ALIASES.get(str(k).strip().lower(), str(k).strip().lower())
        if kk in ('message', 'body', 'redirect', 'tags', 'source'):
            continue
        if kk in STD_KEYS:
            vals[kk] = v
        elif kk in cf_keys:
            custom_raw[kk] = v
        elif str(v).strip():
            extras.append(f'{k}: {v}')
    cols, warns = contact_columns(vals, strict=False)
    if not (cols.get('phone') or cols.get('email') or cols.get('name')):
        c.close()
        return _cors(jsonify({'error': 'Submit at least a name, phone or email'})), 400
    custom = clean_custom_values(c, aid, custom_raw)
    existing = find_duplicate(c, aid, cols.get('phone'), cols.get('email'))
    if existing:
        update_contact_row(c, existing, cols, custom, only_fill=True)
        contact_id, created = existing['id'], False
    else:
        cols['source'] = f'form:{form_key}'
        contact_id, created = insert_contact(c, aid, cols, custom), True
    log_activity(c, contact_id, aid, 'form', f"Submitted form: {form['name']}")
    note = '\n'.join(([f'Message: {message}'] if message else []) + extras + ([f'Warnings: {"; ".join(warns)}'] if warns else []))
    if note:
        c.execute('INSERT INTO notes(contact_id, account_id, body, created_at) VALUES (?, ?, ?, ?)', (contact_id, aid, f"Form \"{form['name']}\":\n{note}", now_iso()))
    if message:
        conv = get_or_create_conversation(c, aid, contact_id)
        c.execute('UPDATE conversations SET last_message=?, last_direction=?, last_at=?, unread=unread+1 WHERE id=?', (message, 'inbound', now_iso(), conv['id']))
        c.execute('INSERT INTO messages(conversation_id, direction, body, sent_at, status) VALUES (?, ?, ?, ?, ?)', (conv['id'], 'inbound', message, now_iso(), 'received'))
    added = add_tags(c, aid, contact_id, d.get('tags')) if d.get('tags') else []
    c.commit()
    acct = c.execute('SELECT * FROM accounts WHERE id=?', (aid,)).fetchone()
    c.close()
    auto_reply = form['auto_reply'] if (form['auto_reply_enabled'] and form['auto_reply']) else (form['acct_auto_reply'] if form['acct_auto_reply_enabled'] else '')
    if auto_reply and cols.get('phone'):
        threading.Thread(target=deliver_sms, args=(acct, contact_id, auto_reply), kwargs={'source': 'form auto-reply'}, daemon=True).start()
    if created:
        trigger_workflows('contact_created', contact_id, aid)
    trigger_workflows('form_submitted', contact_id, aid, {'form_key': form_key})
    for t in added:
        trigger_workflows('tag_added', contact_id, aid, {'tag': t})
    if request.is_json:
        return _cors(jsonify({'ok': True, 'contact_id': contact_id}))
    target = str(d.get('redirect') or '')
    if not re.match(r'^https?://', target):
        return Response('<html><body style="font-family:sans-serif;text-align:center;padding:60px"><h2>Thanks! We received your info.</h2></body></html>', mimetype='text/html')
    return redirect(target)

# --- Workflows ---


@app.get('/api/workflows')
@require_auth
def list_workflows():
    c = db()
    rows = c.execute("SELECT w.*, COUNT(we.id) AS enrollment_count, SUM(we.status='active') AS active_count FROM workflows w "
                     "LEFT JOIN workflow_enrollments we ON we.workflow_id=w.id WHERE w.account_id=? GROUP BY w.id ORDER BY w.created_at DESC", (g.account['id'],)).fetchall()
    c.close()
    return jsonify({'workflows': [dict(r, active_count=r['active_count'] or 0) for r in rows], 'triggers': WORKFLOW_TRIGGERS})


def validate_workflow(d):
    if 'trigger_type' in d and d['trigger_type'] not in WORKFLOW_TRIGGERS:
        raise ValueError('Unknown trigger')
    if 'trigger_config' in d and not isinstance(d['trigger_config'], dict):
        raise ValueError('trigger_config must be an object')
    if 'steps' in d:
        if not isinstance(d['steps'], list):
            raise ValueError('steps must be a list')
        for i, s in enumerate(d['steps'], 1):
            if not isinstance(s, dict) or not s.get('action'):
                raise ValueError(f'Step {i} is invalid')
            cfg = s.get('config') or {}
            a = s['action']
            if a == 'send_sms' and not str(cfg.get('message', '')).strip():
                raise ValueError(f'Step {i}: SMS message is empty')
            if a == 'opportunity' and not cfg.get('pipeline_id'):
                raise ValueError(f'Step {i}: choose a pipeline')
            if a == 'wait':
                try:
                    if float(cfg.get('minutes') or 0) < (0 if cfg.get('mode') == 'before_appointment' else 0.0001):
                        raise ValueError
                except (TypeError, ValueError):
                    raise ValueError(f'Step {i}: wait time must be greater than 0')
            if a in ('add_tag', 'remove_tag') and not str(cfg.get('tag', '')).strip():
                raise ValueError(f'Step {i}: tag name is empty')
            if a == 'webhook' and not re.match(r'^https?://', str(cfg.get('url', ''))):
                raise ValueError(f'Step {i}: webhook URL must start with https://')
            if a == 'update_field' and not str(cfg.get('field', '')).strip():
                raise ValueError(f'Step {i}: choose a field to update')
            if a == 'condition':
                conds = cfg.get('conditions') or ([{'field': cfg.get('field'), 'operator': cfg.get('operator', 'is'), 'value': cfg.get('value', '')}] if cfg.get('field') else [])
                if not conds:
                    raise ValueError(f'Step {i}: condition has no rules')
                for cond in conds:
                    compile_condition(cond)


@app.get('/api/workflows/<workflow_id>')
@require_auth
def get_workflow(workflow_id):
    c = db()
    w = c.execute('SELECT * FROM workflows WHERE id=? AND account_id=?', (workflow_id, g.account['id'])).fetchone()
    c.close()
    if not w:
        return err('Not found', 404)
    d = dict(w)
    d['steps'] = jloads(w['steps'], [])
    d['trigger_config'] = jloads(w['trigger_config'], {})
    return jsonify({'workflow': d})


@app.post('/api/workflows')
@require_auth
def create_workflow():
    d = req_json()
    name = str(d.get('name', '')).strip()
    if not name or not d.get('trigger_type'):
        return err('Name and trigger required')
    try:
        validate_workflow(d)
    except ValueError as e:
        return err(str(e))
    wid = secrets.token_hex(8)
    c = db()
    c.execute('INSERT INTO workflows(id, account_id, name, trigger_type, trigger_config, steps, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
              (wid, g.account['id'], name, d['trigger_type'], json.dumps(d.get('trigger_config') or {}), json.dumps(d.get('steps') or []),
               'published' if d.get('status') == 'published' else 'draft', now_iso()))
    c.commit()
    c.close()
    return jsonify({'id': wid}), 201


@app.patch('/api/workflows/<workflow_id>')
@require_auth
def update_workflow(workflow_id):
    d = req_json()
    try:
        validate_workflow(d)
    except ValueError as e:
        return err(str(e))
    sets, vals = [], []
    for k in ['name', 'trigger_type', 'trigger_config', 'steps', 'status']:
        if k in d:
            if k == 'status' and d[k] not in ('draft', 'published'):
                return err('Bad status')
            sets.append(f'{k}=?')
            vals.append(json.dumps(d[k]) if k in ('trigger_config', 'steps') else d[k])
    if not sets:
        return err('No valid fields')
    c = db()
    n = c.execute(f"UPDATE workflows SET {','.join(sets)} WHERE id=? AND account_id=?", vals + [workflow_id, g.account['id']]).rowcount
    if n and 'steps' in d:
        # Steps were edited: keep active contacts on a valid step index.
        c.execute("UPDATE workflow_enrollments SET current_step=MIN(current_step, ?) WHERE workflow_id=? AND status='active'", (len(d['steps']), workflow_id))
    c.commit()
    c.close()
    return jsonify({'ok': True}) if n else err('Not found', 404)


@app.delete('/api/workflows/<workflow_id>')
@require_auth
def delete_workflow(workflow_id):
    c = db()
    if not c.execute('SELECT 1 FROM workflows WHERE id=? AND account_id=?', (workflow_id, g.account['id'])).fetchone():
        c.close()
        return err('Not found', 404)
    c.execute('DELETE FROM workflow_logs WHERE enrollment_id IN (SELECT id FROM workflow_enrollments WHERE workflow_id=?)', (workflow_id,))
    c.execute('DELETE FROM workflow_enrollments WHERE workflow_id=?', (workflow_id,))
    c.execute('DELETE FROM workflows WHERE id=?', (workflow_id,))
    c.commit()
    c.close()
    return jsonify({'ok': True})


@app.get('/api/workflows/<workflow_id>/logs')
@require_auth
def workflow_logs(workflow_id):
    c = db()
    if not c.execute('SELECT 1 FROM workflows WHERE id=? AND account_id=?', (workflow_id, g.account['id'])).fetchone():
        c.close()
        return err('Not found', 404)
    logs = c.execute('SELECT wl.*, we.contact_id, ct.name AS contact_name, ct.phone AS contact_phone FROM workflow_logs wl JOIN workflow_enrollments we ON we.id=wl.enrollment_id '
                     'JOIN contacts ct ON ct.id=we.contact_id WHERE we.workflow_id=? ORDER BY wl.id DESC LIMIT 300', (workflow_id,)).fetchall()
    enr = c.execute('SELECT we.*, ct.name AS contact_name, ct.phone AS contact_phone FROM workflow_enrollments we JOIN contacts ct ON ct.id=we.contact_id WHERE we.workflow_id=? ORDER BY we.id DESC LIMIT 300', (workflow_id,)).fetchall()
    c.close()
    return jsonify({'logs': [dict(r) for r in logs], 'enrollments': [dict(r) for r in enr]})


@app.post('/api/workflows/<workflow_id>/enrollments/<int:enr_id>/stop')
@require_auth
def stop_enrollment(workflow_id, enr_id):
    c = db()
    n = c.execute("UPDATE workflow_enrollments SET status='stopped', completed_at=? WHERE id=? AND workflow_id=? AND status='active' AND workflow_id IN (SELECT id FROM workflows WHERE account_id=?)",
                  (now_iso(), enr_id, workflow_id, g.account['id'])).rowcount
    c.commit()
    c.close()
    return jsonify({'ok': bool(n)})


WORKFLOW_TEMPLATES = [
    {'name': 'Welcome Sequence', 'trigger_type': 'contact_created', 'trigger_config': {'stop_on_reply': True}, 'steps': [
        {'action': 'send_sms', 'config': {'message': "Hi {{contact.first_name|there}}! Thanks for reaching out to {{location.name}}. We'll be in touch soon."}},
        {'action': 'wait', 'config': {'minutes': 1440}},
        {'action': 'send_sms', 'config': {'message': 'Hi {{contact.first_name|there}}, just checking in. Do you have any questions?'}}]},
    {'name': 'Form Follow-Up', 'trigger_type': 'form_submitted', 'trigger_config': {'stop_on_reply': True}, 'steps': [
        {'action': 'send_sms', 'config': {'message': "Thanks for your inquiry, {{contact.first_name|there}}! We'll get back to you within 24 hours. — {{location.name}}"}},
        {'action': 'add_tag', 'config': {'tag': 'form lead'}},
        {'action': 'wait', 'config': {'minutes': 60}},
        {'action': 'send_sms', 'config': {'message': 'Hi {{contact.first_name|there}}, following up on your form submission. When is a good time to talk?'}}]},
    {'name': 'Reply Alert (email me)', 'trigger_type': 'customer_replied', 'trigger_config': {'allow_reentry': True}, 'steps': [
        {'action': 'add_tag', 'config': {'tag': 'replied'}},
        {'action': 'internal_notify', 'config': {'to': '{{user.email}}', 'subject': 'New reply from {{contact.full_name|a lead}}', 'body': '{{contact.full_name}} ({{contact.phone}}) replied by SMS. Open KoldEmail CRM to respond.'}}]},
    {'name': 'Appointment Reminders', 'trigger_type': 'appointment_booked', 'trigger_config': {'allow_reentry': True}, 'steps': [
        {'action': 'add_tag', 'config': {'tag': 'appointment booked'}},
        {'action': 'wait', 'config': {'mode': 'before_appointment', 'minutes': 1440}},
        {'action': 'condition', 'config': {'conditions': [{'field': 'has_appointment', 'operator': 'is', 'value': 'true'}]}},
        {'action': 'send_sms', 'config': {'message': 'Reminder: your appointment with {{location.name}} is {{appointment.date_time}}. Reply C to confirm or use {{appointment.cancel_link}} to cancel.'}},
        {'action': 'wait', 'config': {'mode': 'before_appointment', 'minutes': 60}},
        {'action': 'condition', 'config': {'conditions': [{'field': 'has_appointment', 'operator': 'is', 'value': 'true'}]}},
        {'action': 'send_sms', 'config': {'message': 'See you in an hour, {{contact.first_name|there}}! — {{location.name}}'}}]},
    {'name': 'New Lead → Pipeline', 'trigger_type': 'form_submitted', 'trigger_config': {}, 'steps': [
        {'action': 'opportunity', 'config': {'pipeline_id': '', 'stage_id': '', 'name': '{{contact.full_name}}', 'value': ''}},
        {'action': 'internal_notify', 'config': {'to': '{{user.email}}', 'subject': 'New lead: {{contact.full_name}}', 'body': '{{contact.full_name}} {{contact.phone}} {{contact.email}} was added to your pipeline.'}}]},
    {'name': 'Deal Won → Thank You', 'trigger_type': 'opportunity_status_changed', 'trigger_config': {'status': 'won', 'allow_reentry': True}, 'steps': [
        {'action': 'add_tag', 'config': {'tag': 'customer'}},
        {'action': 'send_sms', 'config': {'message': 'Thanks for choosing {{location.name}}, {{contact.first_name|there}}! We appreciate your business.'}},
        {'action': 'wait', 'config': {'minutes': 10080}},
        {'action': 'send_sms', 'config': {'message': 'Hi {{contact.first_name|there}}, how did everything go? A quick review would mean a lot to us!'}}]},
    {'name': 'Cold Outreach Follow-Up (3 touch)', 'trigger_type': 'tag_added', 'trigger_config': {'tag': 'outreach', 'stop_on_reply': True}, 'steps': [
        {'action': 'send_sms', 'config': {'message': 'Hi {{contact.first_name|there}}, this is {{user.first_name}} with {{location.name}}. Quick question — are you still the owner of {{contact.address1|the property}}?'}},
        {'action': 'wait', 'config': {'minutes': 2880}},
        {'action': 'send_sms', 'config': {'message': 'Hi {{contact.first_name|there}}, just following up on my last text. Any interest?'}},
        {'action': 'wait', 'config': {'minutes': 4320}},
        {'action': 'send_sms', 'config': {'message': "Last check-in from {{location.name}}. If now isn't a good time, no worries. Reply STOP to opt out."}},
        {'action': 'add_tag', 'config': {'tag': 'no response'}}]},
]


@app.get('/api/workflow-templates')
@require_auth
def list_workflow_templates():
    return jsonify({'templates': WORKFLOW_TEMPLATES})

# --- Inbound SMS ---

STOP_WORDS = {'stop', 'stopall', 'stop all', 'unsubscribe', 'opt out', 'opt-out', 'optout', 'quit', 'cancel', 'end', 'remove me', 'do not contact', 'revoke'}
START_WORDS = {'start', 'unstop', 'subscribe'}


def check_stop_keywords(body, account_id, contact_id, phone):
    """Auto-DNC on STOP words; START re-subscribes. Returns 'stop', 'start' or None."""
    word = re.sub(r'[^a-z\- ]', '', (body or '').lower()).strip()
    c = db()
    try:
        if word in STOP_WORDS:
            c.execute('UPDATE contacts SET dnd=1, updated_at=? WHERE id=?', (now_iso(), contact_id))
            if not is_blocked(c, account_id, phone):
                c.execute('INSERT INTO blocked_numbers(account_id, phone, reason, created_at) VALUES (?, ?, ?, ?)', (account_id, phone, 'STOP keyword', now_iso()))
            log_activity(c, contact_id, account_id, 'dnd', f'Auto-DNC: replied "{body.strip()[:50]}"')
            c.commit()
            sendivo_optout_async(account_id, [phone])
            return 'stop'
        if word in START_WORDS:
            c.execute('UPDATE contacts SET dnd=0, updated_at=? WHERE id=?', (now_iso(), contact_id))
            c.execute('DELETE FROM blocked_numbers WHERE account_id=? AND phone=?', (account_id, phone))
            log_activity(c, contact_id, account_id, 'dnd', 'Re-subscribed (START)')
            c.commit()
            return 'start'
        return None
    finally:
        c.close()


def handle_inbound_sms(acct, from_phone, body, reply_class='', media=None):
    aid = acct['id']
    reply_class = norm_reply_class(reply_class)
    media = [m for m in (media or []) if isinstance(m, str) and m.startswith('http')][:10]
    body = body or ''
    if not body.strip() and media:
        body = '📷 Photo' if len(media) == 1 else f'📷 {len(media)} photos'
    c = db()
    contact = c.execute('SELECT * FROM contacts WHERE account_id=? AND phone=? ORDER BY id LIMIT 1', (aid, from_phone)).fetchone()
    created = False
    if not contact:
        cid = insert_contact(c, aid, {'phone': from_phone, 'source': 'sms-inbound'})
        log_activity(c, cid, aid, 'created', 'Created from inbound SMS')
        contact = c.execute('SELECT * FROM contacts WHERE id=?', (cid,)).fetchone()
        created = True
    cid = contact['id']
    conv = get_or_create_conversation(c, aid, cid)
    now = now_iso()
    c.execute('INSERT INTO messages(conversation_id, direction, body, sent_at, status, reply_class, media) VALUES (?, ?, ?, ?, ?, ?, ?)',
              (conv['id'], 'inbound', body, now, 'received', reply_class, json.dumps(media) if media else ''))
    c.execute('UPDATE conversations SET last_message=?, last_direction=?, last_at=?, unread=unread+1 WHERE id=?', (body, 'inbound', now, conv['id']))
    c.execute('UPDATE contacts SET last_activity_at=? WHERE id=?', (now, cid))
    log_activity(c, cid, aid, 'sms_in', (f'[{SENDIVO_REPLY_CLASSES[reply_class]}] ' if reply_class else '') + body[:300])
    added_tags = []
    if reply_class and reply_class != 'unknown' and _acct(acct, 'sendivo_reply_tags') not in (0, '0'):
        added_tags = add_tags(c, aid, cid, [SENDIVO_REPLY_CLASSES[reply_class].lower()])
    if reply_class == 'optout':
        c.execute('UPDATE contacts SET dnd=1, updated_at=? WHERE id=?', (now_iso(), cid))
        if not is_blocked(c, aid, from_phone):
            c.execute('INSERT INTO blocked_numbers(account_id, phone, reason, created_at) VALUES (?, ?, ?, ?)', (aid, from_phone, 'Opt-out reply', now_iso()))
        log_activity(c, cid, aid, 'dnd', 'Auto-DNC: Sendivo classified the reply as an opt-out')
    c.commit()
    c.close()
    kw = check_stop_keywords(body, aid, cid, from_phone)
    if reply_class == 'optout':
        kw = 'stop'
    stop_on_reply(aid, cid)
    if created:
        trigger_workflows('contact_created', cid, aid)
    for t in added_tags:
        trigger_workflows('tag_added', cid, aid, {'tag': t})
    if kw != 'stop':
        trigger_workflows('customer_replied', cid, aid, {'body': body, 'reply_class': reply_class, 'channel': 'sms'})
    if kw is None and reply_class not in ('auto_reply', 'wrong_contact') and acct['ai_enabled'] and acct['ai_key'] and not contact['dnd']:
        threading.Thread(target=ai_reply_to_contact, args=(aid, cid), daemon=True).start()
    return cid


@app.post('/webhooks/sms/twilio')
def twilio_webhook():
    empty = ('<?xml version="1.0" encoding="UTF-8"?><Response></Response>', 200, {'Content-Type': 'text/xml'})
    phone = normalize_phone(request.form.get('From', ''))
    to_phone = normalize_phone(request.form.get('To', ''))
    body = request.form.get('Body', '')
    if not phone or not to_phone:
        return empty
    c = db()
    acct = c.execute('SELECT * FROM accounts WHERE twilio_phone=? AND active=1 ORDER BY id LIMIT 1', (to_phone,)).fetchone()
    c.close()
    if acct and not twilio_signature_ok(acct['twilio_token']):
        print(f'[TWILIO] Rejected inbound webhook with invalid signature for account {acct["id"]}', flush=True)
        return ('Invalid signature', 403)
    if acct:
        handle_inbound_sms(acct, phone, body)
    return empty


def twilio_signature_ok(auth_token):
    """Validate X-Twilio-Signature (HMAC-SHA1 of URL + sorted POST params). Set TWILIO_VALIDATE=false to disable."""
    if os.environ.get('TWILIO_VALIDATE', 'true').lower() in ('0', 'false', 'no') or not auth_token:
        return True
    import base64
    sig = request.headers.get('X-Twilio-Signature', '')
    if not sig:
        return False
    params = ''.join(k + v for k, v in sorted(request.form.items(multi=True)))
    candidates = {request.url}
    if BASE_URL:
        candidates.add(BASE_URL + request.full_path.rstrip('?'))
    for url in candidates:
        mac = base64.b64encode(hmac.new(auth_token.encode(), (url + params).encode(), 'sha1').digest()).decode()
        if hmac.compare_digest(mac, sig):
            return True
    return False


INBOUND_FROM_KEYS = ('from', 'From', 'from_number', 'from_phone', 'fromNumber', 'sender', 'sender_phone', 'phone', 'phone_number', 'contact_phone', 'msisdn', 'source')
INBOUND_BODY_KEYS = ('body', 'Body', 'message', 'text', 'content', 'message_body', 'msg', 'sms')


def parse_inbound_payload(d, depth=0):
    """Tolerant inbound-SMS parser for provider webhooks: finds the sender phone and text in flat or nested JSON."""
    phone, body = '', ''
    if not isinstance(d, dict) or depth > 3:
        return phone, body
    for k in INBOUND_FROM_KEYS:
        v = d.get(k)
        if isinstance(v, dict):
            v = v.get('phone_number') or v.get('phone') or v.get('number') or ''
        if isinstance(v, (str, int)) and normalize_phone(str(v)):
            phone = normalize_phone(str(v))
            break
    for k in INBOUND_BODY_KEYS:
        v = d.get(k)
        if isinstance(v, str) and v.strip():
            body = v
            break
    if not phone or not body:
        for k in ('data', 'payload', 'message', 'sms', 'object', 'event', 'contact'):
            if isinstance(d.get(k), dict):
                p2, b2 = parse_inbound_payload(d[k], depth + 1)
                phone, body = phone or p2, body or b2
            if phone and body:
                break
    return phone, body


def inbound_is_status_event(d):
    """True for delivery/status callbacks (not customer replies), judged by event/type/direction words."""
    if not isinstance(d, dict):
        return False
    parts = [d.get(k) for k in ('event', 'type', 'event_type', 'direction', 'status')]
    if isinstance(d.get('data'), dict):
        parts += [d['data'].get(k) for k in ('event', 'type', 'event_type', 'direction')]
    words = set(re.findall(r'[a-z]+', ' '.join(str(p) for p in parts if isinstance(p, (str, int))).lower()))
    if words & {'inbound', 'incoming', 'received', 'reply', 'replied', 'mo'}:
        return False
    return bool(words & {'status', 'delivered', 'delivery', 'sent', 'outbound', 'failed', 'undelivered', 'queued', 'dlr'})


@app.post('/webhooks/sms/inbound/<api_key>')
def generic_inbound(api_key):
    """Inbound SMS for non-Twilio providers: POST {from, body} (JSON or form)."""
    d = request.get_json(silent=True) or request.form.to_dict()
    c = db()
    acct = c.execute('SELECT * FROM accounts WHERE api_key=? AND active=1', (api_key,)).fetchone()
    c.close()
    if not acct:
        return err('Unknown account', 404)
    phone, body = parse_inbound_payload(d)
    if not phone:
        return err('"from" must be a valid phone number')
    return jsonify({'ok': True, 'contact_id': handle_inbound_sms(acct, phone, body)})


def sendivo_signature_ok(secret):
    """Sendivo signs webhooks: X-Sendivo-Signature = 'sha256=' + HMAC-SHA256(X-Sendivo-Timestamp + '.' + raw body, signing secret)."""
    sig = request.headers.get('X-Sendivo-Signature', '')
    ts = request.headers.get('X-Sendivo-Timestamp', '')
    if not sig or not ts:
        return False
    want = hmac.new(secret.encode(), (ts + '.').encode() + request.get_data(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig.split('=', 1)[-1].strip().lower(), want)


SENDIVO_FAILED_GROUPS = {'UNDELIVERABLE', 'REJECTED', 'EXPIRED', 'FAILED', 'ERROR'}


@app.post('/webhooks/sms/sendivo/<api_key>')
def sendivo_inbound(api_key):
    """Sendivo webhooks: inbound_message (replies, with reply class + MMS media) and delivery_status (delivered/failed)."""
    d = request.get_json(silent=True) or request.form.to_dict()
    c = db()
    acct = c.execute('SELECT * FROM accounts WHERE api_key=? AND active=1', (api_key,)).fetchone()
    c.close()
    if not acct:
        return err('Unknown account', 404)
    if acct['sendivo_webhook_secret'] and not sendivo_signature_ok(acct['sendivo_webhook_secret']):
        print(f'[SENDIVO] Rejected webhook with a bad signature for account {acct["id"]}', flush=True)
        return err('Invalid signature', 403)
    event = str(request.headers.get('X-Sendivo-Event') or (d.get('event') if isinstance(d, dict) else '') or '').lower()
    data = d.get('data') if isinstance(d, dict) and isinstance(d.get('data'), dict) else (d if isinstance(d, dict) else {})
    if event == 'delivery_status':
        mid = str(data.get('message_id') or '')
        status = str(data.get('status') or '').lower()
        group = str(data.get('status_group') or '').upper()
        new = 'delivered' if (status == 'delivered' or group == 'DELIVERED') else ('failed' if (group in SENDIVO_FAILED_GROUPS or status in ('failed', 'undelivered', 'rejected', 'expired')) else '')
        if not mid or not new:
            return jsonify({'ok': True, 'ignored': 'no change'})
        c = db()
        m = c.execute("""SELECT m.id, m.status, cv.contact_id FROM messages m JOIN conversations cv ON cv.id=m.conversation_id
                         WHERE m.provider_id=? AND cv.account_id=? LIMIT 1""", (mid, acct['id'])).fetchone()
        if m and m['status'] != new:
            c.execute('UPDATE messages SET status=?, error=? WHERE id=?', (new, '' if new == 'delivered' else str(data.get('status_description') or status or 'Undelivered')[:300], m['id']))
            if new == 'failed':
                log_activity(c, m['contact_id'], acct['id'], 'sms_failed', f"Not delivered: {data.get('status_description') or status}")
            c.commit()
        c.close()
        return jsonify({'ok': True, 'updated': bool(m)})
    if event in ('phone_number_ready', 'deal_status_updated'):
        return jsonify({'ok': True, 'ignored': event})
    if event != 'inbound_message' and inbound_is_status_event(d):
        return jsonify({'ok': True, 'ignored': 'status event'})
    phone, body = parse_inbound_payload(d)
    media = [x.get('url') for x in (data.get('media') or []) if isinstance(x, dict)] if isinstance(data.get('media'), list) else []
    if not body and not media and isinstance(data.get('message'), str):
        body = data['message']
    if not phone:
        print(f'[SENDIVO] Inbound webhook without a sender phone for account {acct["id"]}: {str(d)[:300]}', flush=True)
        return jsonify({'ok': True, 'ignored': 'no sender phone'})
    if acct['sendivo_from'] and phone == acct['sendivo_from']:
        return jsonify({'ok': True, 'ignored': 'own number'})
    cid = handle_inbound_sms(acct, phone, body, data.get('response_class') or data.get('reply_class') or '', media)
    return jsonify({'ok': True, 'contact_id': cid})


SLUG_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,40}$')


def trigger_link_slug(name):
    return re.sub(r'[^a-z0-9]+', '_', name.lower()).strip('_')[:40] or 'link'


@app.get('/api/trigger-links')
@require_auth
def list_trigger_links():
    c = db()
    st = link_stats(c, g.account['id'])
    rows = [dict(r, **st.get(r['id'], {'clicks': 0, 'contacts': 0}), token='{{trigger_link.%s}}' % r['slug'])
            for r in c.execute('SELECT * FROM trigger_links WHERE account_id=? ORDER BY name', (g.account['id'],))]
    c.close()
    return jsonify({'links': rows})


@app.post('/api/trigger-links')
@require_auth
def create_trigger_link():
    d = req_json()
    name, url = str(d.get('name', '')).strip(), str(d.get('url', '')).strip()
    if not name:
        return err('Give the link a name')
    if not re.match(r'^https?://[^\s]+\.[^\s]+', url):
        return err('Enter a full URL starting with https://')
    slug = trigger_link_slug(name)
    c = db()
    base, n = slug, 2
    while c.execute('SELECT 1 FROM trigger_links WHERE account_id=? AND slug=?', (g.account['id'], slug)).fetchone():
        slug = f'{base}_{n}'
        n += 1
    lid = c.execute('INSERT INTO trigger_links(account_id, name, slug, url, created_at) VALUES (?, ?, ?, ?, ?)', (g.account['id'], name[:100], slug, url[:2000], now_iso())).lastrowid
    c.commit()
    c.close()
    return jsonify({'id': lid, 'slug': slug, 'token': '{{trigger_link.%s}}' % slug}), 201


@app.patch('/api/trigger-links/<int:link_id>')
@require_auth
def update_trigger_link(link_id):
    d = req_json()
    c = db()
    row = c.execute('SELECT * FROM trigger_links WHERE id=? AND account_id=?', (link_id, g.account['id'])).fetchone()
    if not row:
        c.close()
        return err('Not found', 404)
    name = str(d.get('name', row['name'])).strip() or row['name']
    url = str(d.get('url', row['url'])).strip()
    if not re.match(r'^https?://[^\s]+\.[^\s]+', url):
        c.close()
        return err('Enter a full URL starting with https://')
    c.execute('UPDATE trigger_links SET name=?, url=? WHERE id=?', (name[:100], url[:2000], link_id))
    c.execute('UPDATE short_links SET url=? WHERE link_id=? AND account_id=?', (url[:2000], link_id, g.account['id']))  # already-sent links follow the new URL
    c.commit()
    c.close()
    return jsonify({'ok': True})


@app.delete('/api/trigger-links/<int:link_id>')
@require_auth
def delete_trigger_link(link_id):
    c = db()
    n = c.execute('DELETE FROM trigger_links WHERE id=? AND account_id=?', (link_id, g.account['id'])).rowcount
    c.commit()
    c.close()
    return jsonify({'ok': True}) if n else err('Not found', 404)


@app.route('/l/<code>', methods=['GET', 'HEAD'])
def follow_link(code):
    """Tracked redirect. Link-preview bots, mail scanners and HEAD requests are redirected without counting a click."""
    c = db()
    s = c.execute('SELECT * FROM short_links WHERE code=?', (code,)).fetchone()
    if not s:
        c.close()
        return ('Link not found', 404)
    url = s['url']
    ua = request.headers.get('User-Agent', '')
    if request.method == 'HEAD' or not ua or BOT_UA_RE.search(ua):
        c.close()
        return redirect(url, 302)
    first = not s['first_clicked_at']
    now = now_iso()
    c.execute('UPDATE short_links SET clicks=clicks+1, first_clicked_at=CASE WHEN first_clicked_at=\'\' THEN ? ELSE first_clicked_at END WHERE code=?', (now, code))
    c.execute('INSERT INTO link_clicks(account_id, code, contact_id, link_id, campaign_id, url, clicked_at) VALUES (?, ?, ?, ?, ?, ?, ?)',
              (s['account_id'], code, s['contact_id'], s['link_id'], s['campaign_id'], url, now))
    name = ''
    if s['link_id']:
        lk = c.execute('SELECT name FROM trigger_links WHERE id=?', (s['link_id'],)).fetchone()
        name = lk['name'] if lk else ''
    fire = False
    if s['contact_id'] and first:
        log_activity(c, s['contact_id'], s['account_id'], 'link_click', f'Clicked {name or "a link"}: {url[:200]}')
        c.execute('UPDATE contacts SET last_activity_at=? WHERE id=?', (now, s['contact_id']))
        fire = bool(s['link_id']) and not c.execute('SELECT 1 FROM link_clicks WHERE contact_id=? AND link_id=? AND code<>? LIMIT 1', (s['contact_id'], s['link_id'], code)).fetchone()
    c.commit()
    c.close()
    if fire:
        threading.Thread(target=trigger_workflows, args=('trigger_link_clicked', s['contact_id'], s['account_id'], {'link_id': s['link_id'], 'url': url}), daemon=True).start()
    return redirect(url, 302)


@app.post('/api/settings/email/test')
@require_auth
def email_test():
    """Check the saved SMTP (and IMAP) settings; optionally send a test email."""
    d = req_json()
    a = g.account
    cfg = account_smtp(a)
    if not cfg:
        return err('Connect an email server first (server, from address and password), then Save')
    out = {'smtp': None, 'imap': None}
    to = str(d.get('to') or '').strip()
    try:
        if to:
            if not EMAIL_RE.match(to):
                return err('Enter a valid email address to send the test to')
            ok, e, _ = send_email_via(cfg, to, f'Test email from {a["name"]}', f'This is a test email from KoldEmail CRM.\n\nIt was sent through {cfg["host"]} as {cfg["from_addr"]}. If you can read this, sending works.')
            out['smtp'] = 'ok' if ok else e
        else:
            s = _smtp_http(cfg)
            try:
                s.quit()
            except Exception:
                pass
            out['smtp'] = 'ok'
    except ValueError as e:
        out['smtp'] = str(e)
    except Exception as e:
        out['smtp'] = smtp_error_text(e)
    if account_imap(a):
        try:
            m = _imap_http(account_imap(a))
            try:
                m.logout()
            except Exception:
                pass
            out['imap'] = 'ok'
        except ValueError as e:
            out['imap'] = str(e)
        except Exception as e:
            out['imap'] = smtp_error_text(e)
    return jsonify(out)


@app.post('/api/settings/email/check-replies')
@require_auth
def email_check_now():
    return jsonify(poll_account_inbox(g.account['id']))


@app.get('/api/settings/sendivo/overview')
@require_auth
def sendivo_overview():
    """Live Sendivo account snapshot: numbers, 10DLC campaigns, last-30-day delivery metrics."""
    sv = sendivo_for(g.account)
    if not sv:
        return err('Sendivo is not connected', 400)
    out = {}
    end = datetime.now(timezone.utc).date()
    calls = {'numbers': ('/phone-numbers', None), 'campaigns': ('/campaigns', None),
             'metrics': ('/delivery-metrics', {'start_date': (end - timedelta(days=29)).isoformat(), 'end_date': end.isoformat()})}
    for k, (path, params) in calls.items():
        try:
            ok, res = sv.api('GET', path, params=params, timeout=20)
        except requests.RequestException as e:
            ok, res = False, f'Could not reach Sendivo: {e}'
        out[k] = res if ok else None
        if not ok:
            out.setdefault('errors', {})[k] = res
    if isinstance(out.get('numbers'), list):
        out['numbers'] = [{'id': n.get('id'), 'phone': normalize_phone(str(n.get('phone_number') or '')) or n.get('phone_number'), 'name': n.get('friendly_name') or '',
                           'status': n.get('messaging_status') or n.get('number_status') or '', 'campaign': (n.get('campaign') or {}).get('name', '') if isinstance(n.get('campaign'), dict) else ''}
                          for n in out['numbers'] if isinstance(n, dict)]
    if isinstance(out.get('campaigns'), list):
        out['campaigns'] = [{'id': x.get('id'), 'name': x.get('name') or '', 'status': x.get('status') or '', 'brand': (x.get('brand') or {}).get('name', '') if isinstance(x.get('brand'), dict) else '',
                             'numbers': len(x.get('phone_numbers') or [])} for x in out['campaigns'] if isinstance(x, dict)]
    return jsonify(out)


@app.post('/api/settings/sendivo/test')
@require_auth
def sendivo_test():
    """Check a Sendivo API key (the one typed in, or the saved one) and return its phone numbers."""
    d = req_json()
    key = str(d.get('key') or '').strip()
    if not key or key.startswith('•'):
        key = g.account['sendivo_key']
    if not key:
        return err('Paste your Sendivo API key first')
    try:
        ok, res = sendivo_numbers(key, str(d.get('base') or g.account['sendivo_base'] or ''))
    except requests.RequestException as e:
        return err(f'Could not reach Sendivo: {e}', 502)
    if not ok:
        return err(f'Sendivo rejected the key: {res}', 400)
    return jsonify({'ok': True, 'numbers': res})


# =====================================================================
# Opportunities / pipelines (GHL "Opportunities")
# =====================================================================

OPP_STATUSES = ('open', 'won', 'lost', 'abandoned')
DEFAULT_STAGES = ['New Lead', 'Contacted', 'Appointment Set', 'Proposal Sent', 'Closed']


def create_pipeline(c, account_id, name, stages):
    pos = c.execute('SELECT COALESCE(MAX(position),0)+1 FROM pipelines WHERE account_id=?', (account_id,)).fetchone()[0]
    pid = c.execute('INSERT INTO pipelines(account_id, name, position, created_at) VALUES (?, ?, ?, ?)', (account_id, name, pos, now_iso())).lastrowid
    for i, s in enumerate(stages):
        c.execute('INSERT INTO pipeline_stages(pipeline_id, account_id, name, position, created_at) VALUES (?, ?, ?, ?, ?)', (pid, account_id, s, i, now_iso()))
    return pid


def pipelines_payload(c, account_id):
    out = []
    for p in c.execute('SELECT * FROM pipelines WHERE account_id=? ORDER BY position, id', (account_id,)).fetchall():
        stages = [dict(s) for s in c.execute('SELECT id, name, position FROM pipeline_stages WHERE pipeline_id=? ORDER BY position, id', (p['id'],))]
        for s in stages:
            r = c.execute("SELECT COUNT(*) n, COALESCE(SUM(value),0) v FROM opportunities WHERE stage_id=? AND status='open'", (s['id'],)).fetchone()
            s['open_count'], s['open_value'] = r['n'], r['v']
        out.append({'id': p['id'], 'name': p['name'], 'stages': stages})
    return out


def upsert_opportunity_for_contact(c, account_id, contact_id, pipeline_id, stage_id=None, name='', value=None, status=None, source=''):
    """Create the contact's opportunity in a pipeline, or move/update their existing open one.
    Returns {'id', 'detail', 'triggers': [(trigger, data)]} — caller commits and fires triggers."""
    p = c.execute('SELECT * FROM pipelines WHERE id=? AND account_id=?', (pipeline_id, account_id)).fetchone()
    if not p:
        raise ValueError('Pipeline not found')
    stages = c.execute('SELECT * FROM pipeline_stages WHERE pipeline_id=? ORDER BY position, id', (p['id'],)).fetchall()
    if not stages:
        raise ValueError('Pipeline has no stages')
    stage = next((s for s in stages if str(s['id']) == str(stage_id)), None) if stage_id else None
    if status and status not in OPP_STATUSES:
        raise ValueError('Bad status')
    try:
        val = float(str(value).replace(',', '').replace('$', '')) if value not in (None, '') else None
    except ValueError:
        val = None
    existing = c.execute("SELECT * FROM opportunities WHERE contact_id=? AND pipeline_id=? ORDER BY (status='open') DESC, id DESC LIMIT 1", (contact_id, p['id'])).fetchone()
    trig = []
    now = now_iso()
    data = {'pipeline_id': p['id']}
    if existing is None:
        stage = stage or stages[0]
        ct = c.execute('SELECT name, phone, email FROM contacts WHERE id=?', (contact_id,)).fetchone()
        oname = name or (ct['name'] or ct['phone'] or ct['email'] or 'Opportunity')
        oid = c.execute('INSERT INTO opportunities(account_id, pipeline_id, stage_id, contact_id, name, value, status, source, created_at, updated_at, stage_changed_at) '
                        'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', (account_id, p['id'], stage['id'], contact_id, oname[:200], val or 0, status or 'open', source, now, now, now)).lastrowid
        log_activity(c, contact_id, account_id, 'opportunity', f"Opportunity created: {oname} → {p['name']} / {stage['name']}")
        trig.append(('opportunity_created', dict(data, stage_id=stage['id'], status=status or 'open')))
        return {'id': oid, 'detail': f"Created opportunity in {p['name']} / {stage['name']}", 'triggers': trig}
    sets, vals = ['updated_at=?'], [now]
    detail = []
    if stage and stage['id'] != existing['stage_id']:
        sets += ['stage_id=?', 'stage_changed_at=?']
        vals += [stage['id'], now]
        trig.append(('opportunity_stage_changed', dict(data, stage_id=stage['id'])))
        log_activity(c, contact_id, account_id, 'opportunity', f"Moved to stage: {stage['name']}")
        detail.append(f"moved to {stage['name']}")
    if status and status != existing['status']:
        sets.append('status=?')
        vals.append(status)
        trig.append(('opportunity_status_changed', dict(data, status=status)))
        log_activity(c, contact_id, account_id, 'opportunity', f'Opportunity marked {status}')
        detail.append(f'marked {status}')
    if val is not None:
        sets.append('value=?')
        vals.append(val)
    if name:
        sets.append('name=?')
        vals.append(name[:200])
    c.execute(f"UPDATE opportunities SET {','.join(sets)} WHERE id=?", vals + [existing['id']])
    return {'id': existing['id'], 'detail': 'Opportunity ' + (', '.join(detail) or 'updated'), 'triggers': trig}


@app.get('/api/pipelines')
@require_auth
def list_pipelines():
    c = db()
    if not c.execute('SELECT 1 FROM pipelines WHERE account_id=?', (g.account['id'],)).fetchone():
        create_pipeline(c, g.account['id'], 'Sales Pipeline', DEFAULT_STAGES)
        c.commit()
    out = pipelines_payload(c, g.account['id'])
    c.close()
    return jsonify({'pipelines': out, 'statuses': OPP_STATUSES})


def _stage_names(d):
    stages = d.get('stages') or []
    out = []
    for s in stages:
        if isinstance(s, dict):
            nm = str(s.get('name', '')).strip()
            if nm:
                out.append({'id': s.get('id'), 'name': nm[:100]})
        elif str(s).strip():
            out.append({'id': None, 'name': str(s).strip()[:100]})
    return out


@app.post('/api/pipelines')
@require_auth
def create_pipeline_api():
    d = req_json()
    name = str(d.get('name', '')).strip()
    stages = [s['name'] for s in _stage_names(d)] or DEFAULT_STAGES
    if not name:
        return err('Pipeline name required')
    c = db()
    pid = create_pipeline(c, g.account['id'], name, stages)
    c.commit()
    c.close()
    return jsonify({'id': pid}), 201


@app.patch('/api/pipelines/<int:pid>')
@require_auth
def update_pipeline(pid):
    """Rename and/or replace the stage list. Stages are matched by id; removed stages must be empty
    (or their open deals move to `move_to_stage_index`, default the first stage)."""
    d = req_json()
    aid = g.account['id']
    c = db()
    p = c.execute('SELECT * FROM pipelines WHERE id=? AND account_id=?', (pid, aid)).fetchone()
    if not p:
        c.close()
        return err('Not found', 404)
    if 'name' in d and str(d['name']).strip():
        c.execute('UPDATE pipelines SET name=? WHERE id=?', (str(d['name']).strip()[:100], pid))
    if 'stages' in d:
        stages = _stage_names(d)
        if not stages:
            c.close()
            return err('A pipeline needs at least one stage')
        current = {s['id']: s for s in c.execute('SELECT * FROM pipeline_stages WHERE pipeline_id=?', (pid,))}
        keep_ids = []
        for i, s in enumerate(stages):
            sid = int(s['id']) if s.get('id') and int(s['id']) in current else None
            if sid:
                c.execute('UPDATE pipeline_stages SET name=?, position=? WHERE id=?', (s['name'], i, sid))
            else:
                sid = c.execute('INSERT INTO pipeline_stages(pipeline_id, account_id, name, position, created_at) VALUES (?, ?, ?, ?, ?)', (pid, aid, s['name'], i, now_iso())).lastrowid
            keep_ids.append(sid)
        removed = [sid for sid in current if sid not in keep_ids]
        if removed:
            target = keep_ids[0]
            ph = ','.join('?' * len(removed))
            c.execute(f'UPDATE opportunities SET stage_id=?, updated_at=? WHERE stage_id IN ({ph})', [target, now_iso()] + removed)
            c.execute(f'DELETE FROM pipeline_stages WHERE id IN ({ph})', removed)
    c.commit()
    out = next((x for x in pipelines_payload(c, aid) if x['id'] == pid), None)
    c.close()
    return jsonify({'ok': True, 'pipeline': out})


@app.delete('/api/pipelines/<int:pid>')
@require_auth
def delete_pipeline(pid):
    c = db()
    if not c.execute('SELECT 1 FROM pipelines WHERE id=? AND account_id=?', (pid, g.account['id'])).fetchone():
        c.close()
        return err('Not found', 404)
    n = c.execute('SELECT COUNT(*) FROM opportunities WHERE pipeline_id=?', (pid,)).fetchone()[0]
    if n and not req_json().get('force') and request.args.get('force') != '1':
        c.close()
        return err(f'This pipeline has {n} opportunities. Delete or move them first.', 409)
    c.execute('DELETE FROM opportunities WHERE pipeline_id=?', (pid,))
    c.execute('DELETE FROM pipeline_stages WHERE pipeline_id=?', (pid,))
    c.execute('DELETE FROM pipelines WHERE id=?', (pid,))
    c.commit()
    c.close()
    return jsonify({'ok': True})


def opp_row(r):
    d = dict(r)
    return d


OPP_SELECT = ('SELECT o.*, ct.name AS contact_name, ct.phone AS contact_phone, ct.email AS contact_email, s.name AS stage_name, p.name AS pipeline_name '
              'FROM opportunities o JOIN contacts ct ON ct.id=o.contact_id JOIN pipeline_stages s ON s.id=o.stage_id JOIN pipelines p ON p.id=o.pipeline_id ')


@app.get('/api/opportunities')
@require_auth
def list_opportunities():
    sql = OPP_SELECT + 'WHERE o.account_id=?'
    params = [g.account['id']]
    if request.args.get('pipeline_id'):
        sql += ' AND o.pipeline_id=?'
        params.append(request.args['pipeline_id'])
    if request.args.get('contact_id'):
        sql += ' AND o.contact_id=?'
        params.append(request.args['contact_id'])
    st = request.args.get('status', 'open')
    if st in OPP_STATUSES:
        sql += ' AND o.status=?'
        params.append(st)
    q = request.args.get('q', '').strip()
    if q:
        sql += " AND (o.name LIKE ? ESCAPE '\\' OR ct.name LIKE ? ESCAPE '\\' OR ct.phone LIKE ? ESCAPE '\\' OR ct.email LIKE ? ESCAPE '\\')"
        params += [f'%{_like(q)}%'] * 4
    sql += ' ORDER BY o.updated_at DESC LIMIT 2000'
    c = db()
    rows = [opp_row(r) for r in c.execute(sql, params)]
    c.close()
    return jsonify({'opportunities': rows})


@app.post('/api/opportunities')
@require_auth
def create_opportunity():
    d = req_json()
    aid = g.account['id']
    c = db()
    contact_id = d.get('contact_id')
    try:
        if not contact_id:
            nc = d.get('new_contact') or {}
            cols, _ = contact_columns(nc, strict=True)
            if not (cols.get('phone') or cols.get('email') or cols.get('name')):
                raise ValueError('Pick a contact or enter a new contact\'s name, phone or email')
            dup = find_duplicate(c, aid, cols.get('phone'), cols.get('email'))
            if dup:
                contact_id = dup['id']
            else:
                contact_id = insert_contact(c, aid, cols)
                log_activity(c, contact_id, aid, 'created', 'Contact created with opportunity')
        elif not own_contact(c, contact_id):
            raise ValueError('Contact not found')
        p = c.execute('SELECT * FROM pipelines WHERE id=? AND account_id=?', (d.get('pipeline_id'), aid)).fetchone()
        if not p:
            raise ValueError('Pipeline not found')
        stage = c.execute('SELECT * FROM pipeline_stages WHERE id=? AND pipeline_id=?', (d.get('stage_id'), p['id'])).fetchone() \
            or c.execute('SELECT * FROM pipeline_stages WHERE pipeline_id=? ORDER BY position, id LIMIT 1', (p['id'],)).fetchone()
        status = d.get('status') or 'open'
        if status not in OPP_STATUSES:
            raise ValueError('Bad status')
        try:
            value = float(str(d.get('value') or 0).replace(',', '').replace('$', ''))
        except ValueError:
            raise ValueError('Value must be a number')
        ct = c.execute('SELECT name, phone, email FROM contacts WHERE id=?', (contact_id,)).fetchone()
        name = str(d.get('name') or '').strip() or ct['name'] or ct['phone'] or ct['email'] or 'Opportunity'
    except ValueError as e:
        c.close()
        return err(str(e))
    now = now_iso()
    oid = c.execute('INSERT INTO opportunities(account_id, pipeline_id, stage_id, contact_id, name, value, status, source, notes, created_at, updated_at, stage_changed_at) '
                    'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', (aid, p['id'], stage['id'], contact_id, name[:200], value, status, str(d.get('source') or ''),
                                                                    str(d.get('notes') or ''), now, now, now)).lastrowid
    log_activity(c, contact_id, aid, 'opportunity', f"Opportunity created: {name} → {p['name']} / {stage['name']}")
    c.commit()
    c.close()
    trigger_workflows('opportunity_created', contact_id, aid, {'pipeline_id': p['id'], 'stage_id': stage['id'], 'status': status})
    return jsonify({'id': oid, 'contact_id': contact_id}), 201


@app.patch('/api/opportunities/<int:oid>')
@require_auth
def update_opportunity(oid):
    d = req_json()
    aid = g.account['id']
    c = db()
    o = c.execute('SELECT * FROM opportunities WHERE id=? AND account_id=?', (oid, aid)).fetchone()
    if not o:
        c.close()
        return err('Not found', 404)
    sets, vals, trig = ['updated_at=?'], [now_iso()], []
    pipeline_id = o['pipeline_id']
    if d.get('pipeline_id') and int(d['pipeline_id']) != o['pipeline_id']:
        p = c.execute('SELECT * FROM pipelines WHERE id=? AND account_id=?', (d['pipeline_id'], aid)).fetchone()
        if not p:
            c.close()
            return err('Pipeline not found')
        pipeline_id = p['id']
        sets.append('pipeline_id=?')
        vals.append(pipeline_id)
        if not d.get('stage_id'):
            d['stage_id'] = c.execute('SELECT id FROM pipeline_stages WHERE pipeline_id=? ORDER BY position, id LIMIT 1', (pipeline_id,)).fetchone()['id']
    if d.get('stage_id') and (int(d['stage_id']) != o['stage_id'] or pipeline_id != o['pipeline_id']):
        s = c.execute('SELECT * FROM pipeline_stages WHERE id=? AND pipeline_id=?', (d['stage_id'], pipeline_id)).fetchone()
        if not s:
            c.close()
            return err('Stage not found in this pipeline')
        sets += ['stage_id=?', 'stage_changed_at=?']
        vals += [s['id'], now_iso()]
        trig.append(('opportunity_stage_changed', {'pipeline_id': pipeline_id, 'stage_id': s['id']}))
        log_activity(c, o['contact_id'], aid, 'opportunity', f"{o['name']}: moved to {s['name']}")
    if 'status' in d and d['status'] != o['status']:
        if d['status'] not in OPP_STATUSES:
            c.close()
            return err('Bad status')
        sets.append('status=?')
        vals.append(d['status'])
        trig.append(('opportunity_status_changed', {'pipeline_id': pipeline_id, 'status': d['status']}))
        log_activity(c, o['contact_id'], aid, 'opportunity', f"{o['name']}: marked {d['status']}")
    if 'value' in d:
        try:
            sets.append('value=?')
            vals.append(float(str(d['value'] or 0).replace(',', '').replace('$', '')))
        except ValueError:
            c.close()
            return err('Value must be a number')
    for k in ('name', 'source', 'notes'):
        if k in d:
            v = str(d[k] or '').strip()
            if k == 'name' and not v:
                continue
            sets.append(f'{k}=?')
            vals.append(v[:5000])
    c.execute(f"UPDATE opportunities SET {','.join(sets)} WHERE id=?", vals + [oid])
    c.commit()
    c.close()
    for t, data in trig:
        trigger_workflows(t, o['contact_id'], aid, data)
    return jsonify({'ok': True})


@app.delete('/api/opportunities/<int:oid>')
@require_auth
def delete_opportunity(oid):
    c = db()
    n = c.execute('DELETE FROM opportunities WHERE id=? AND account_id=?', (oid, g.account['id'])).rowcount
    c.commit()
    c.close()
    return jsonify({'ok': True}) if n else err('Not found', 404)

# =====================================================================
# Calendars, appointments and public booking pages
# =====================================================================

WEEKDAYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun']
DEFAULT_AVAILABILITY = {d: ([['09:00', '17:00']] if d not in ('sat', 'sun') else []) for d in WEEKDAYS}


def cal_tz(cal, account=None):
    from zoneinfo import ZoneInfo
    for name in (cal['timezone'] if cal is not None else '', account['timezone'] if account is not None else '', 'America/New_York'):
        if name:
            try:
                return ZoneInfo(name)
            except Exception:
                continue
    return timezone.utc


def clean_availability(av):
    out = {}
    if not isinstance(av, dict):
        av = {}
    for d in WEEKDAYS:
        wins = []
        for w in av.get(d) or []:
            try:
                a, b = str(w[0]), str(w[1])
                ta, tb = datetime.strptime(a, '%H:%M'), datetime.strptime(b, '%H:%M')
            except (ValueError, IndexError, TypeError):
                continue
            if tb > ta:
                wins.append([a, b])
        out[d] = wins
    return out


def busy_intervals(c, calendar_id, start, end, buffer_min, exclude_id=None):
    rows = c.execute("SELECT id, start_at, end_at FROM appointments WHERE calendar_id=? AND status!='cancelled' AND end_at>? AND start_at<?",
                     (calendar_id, to_iso(start - timedelta(days=1)), to_iso(end + timedelta(days=1)))).fetchall()
    buf = timedelta(minutes=buffer_min or 0)
    return [(parse_iso(r['start_at']) - buf, parse_iso(r['end_at']) + buf) for r in rows if r['id'] != exclude_id]


def compute_slots(c, cal, account, days=None):
    tz = cal_tz(cal, account)
    av = clean_availability(jloads(cal['availability'], {}))
    dur = timedelta(minutes=int(cal['duration'] or 30))
    step = timedelta(minutes=max(5, int(cal['slot_interval'] or cal['duration'] or 30)))
    earliest = now_dt() + timedelta(minutes=int(cal['min_notice_minutes'] or 0))
    days = min(int(days or cal['days_ahead'] or 30), 90)
    today = now_dt().astimezone(tz).date()
    end_all = datetime.combine(today + timedelta(days=days + 1), datetime.min.time(), tz)
    busy = busy_intervals(c, cal['id'], now_dt(), end_all.astimezone(timezone.utc), cal['buffer_minutes'])
    busy += google_busy(cal, now_dt(), end_all.astimezone(timezone.utc))
    slots = []
    for i in range(days + 1):
        day = today + timedelta(days=i)
        for a, b in av[WEEKDAYS[day.weekday()]]:
            t = datetime.combine(day, datetime.strptime(a, '%H:%M').time(), tz)
            stop = datetime.combine(day, datetime.strptime(b, '%H:%M').time(), tz)
            while t + dur <= stop:
                su, eu = t.astimezone(timezone.utc), (t + dur).astimezone(timezone.utc)
                if su >= earliest and not any(su < be and eu > bs for bs, be in busy):
                    slots.append(to_iso(su))
                t += step
    return slots


def calendar_dict(r):
    d = dict(r)
    d['availability'] = clean_availability(jloads(r['availability'], {}))
    d['booking_url'] = f"{BASE_URL or request.host_url.rstrip('/')}/book/{r['slug']}"
    return d



CAL_INT_FIELDS = {'duration': (5, 480), 'slot_interval': (5, 480), 'buffer_minutes': (0, 240), 'min_notice_minutes': (0, 43200), 'days_ahead': (1, 90)}


def calendar_values(d, existing=None):
    v = {}
    if 'name' in d:
        v['name'] = str(d['name']).strip()[:100]
        if not v['name']:
            raise ValueError('Calendar name required')
    if 'description' in d:
        v['description'] = str(d['description'] or '')[:2000]
    for k, (lo, hi) in CAL_INT_FIELDS.items():
        if k in d:
            try:
                n = int(float(d[k]))
            except (TypeError, ValueError):
                raise ValueError(f'{k} must be a number')
            if not lo <= n <= hi:
                raise ValueError(f'{k} must be between {lo} and {hi}')
            v[k] = n
    if 'timezone' in d:
        tzname = str(d['timezone'] or '').strip()
        if tzname:
            try:
                from zoneinfo import ZoneInfo
                ZoneInfo(tzname)
            except Exception:
                raise ValueError(f'Unknown timezone: {tzname}')
        v['timezone'] = tzname
    if 'availability' in d:
        v['availability'] = json.dumps(clean_availability(d['availability']))
    if 'confirmation_sms' in d:
        v['confirmation_sms'] = str(d['confirmation_sms'] or '')[:1000]
    for k in ('notify_owner', 'active'):
        if k in d:
            v[k] = 1 if d[k] in (1, True, '1', 'true', 'on') else 0
    if 'google_check_busy' in d:
        v['google_check_busy'] = 1 if d['google_check_busy'] in (1, True, '1', 'true', 'on') else 0
    if 'google_calendar_id' in d:
        v['google_calendar_id'] = str(d['google_calendar_id'] or '')[:300]
    if 'google_connection_id' in d:
        gid = d['google_connection_id']
        if gid in (None, '', 0, '0'):
            v['google_connection_id'] = None
        else:
            c = db()
            ok = c.execute('SELECT 1 FROM google_connections WHERE id=? AND account_id=?', (gid, g.account['id'])).fetchone()
            c.close()
            if not ok:
                raise ValueError('Google account not found — connect it in Settings → Integrations')
            v['google_connection_id'] = int(gid)
    if 'slug' in d:
        slug = re.sub(r'[^a-z0-9-]+', '-', str(d['slug']).lower()).strip('-')[:60]
        if not slug:
            raise ValueError('Booking link (slug) required')
        v['slug'] = slug
    return v


def unique_slug(c, base, exclude_id=None):
    base = re.sub(r'[^a-z0-9-]+', '-', base.lower()).strip('-')[:50] or 'book'
    slug, n = base, 2
    while c.execute('SELECT 1 FROM calendars WHERE slug=? AND id!=?', (slug, exclude_id or 0)).fetchone():
        slug = f'{base}-{n}'
        n += 1
    return slug


@app.get('/api/calendars')
@require_auth
def list_calendars():
    c = db()
    rows = [calendar_dict(r) for r in c.execute('SELECT * FROM calendars WHERE account_id=? ORDER BY id', (g.account['id'],))]
    c.close()
    return jsonify({'calendars': rows, 'weekdays': WEEKDAYS})


@app.post('/api/calendars')
@require_auth
def create_calendar():
    d = req_json()
    try:
        v = calendar_values(d)
    except ValueError as e:
        return err(str(e))
    if not v.get('name'):
        return err('Calendar name required')
    c = db()
    v['slug'] = unique_slug(c, v.get('slug') or f"{g.account['name']}-{v['name']}")
    v.setdefault('availability', json.dumps(DEFAULT_AVAILABILITY))
    v.setdefault('timezone', g.account['timezone'] or 'America/New_York')
    v.setdefault('confirmation_sms', "Hi {{contact.first_name|there}}, you're booked with {{location.name}} for {{appointment.date_time}}. Need to cancel? {{appointment.cancel_link}}")
    v['account_id'] = g.account['id']
    v['created_at'] = now_iso()
    keys = list(v)
    cid = c.execute(f"INSERT INTO calendars({','.join(keys)}) VALUES ({','.join('?' * len(keys))})", [v[k] for k in keys]).lastrowid
    c.commit()
    row = calendar_dict(c.execute('SELECT * FROM calendars WHERE id=?', (cid,)).fetchone())
    c.close()
    return jsonify({'calendar': row}), 201


@app.patch('/api/calendars/<int:cal_id>')
@require_auth
def update_calendar(cal_id):
    d = req_json()
    c = db()
    cal = c.execute('SELECT * FROM calendars WHERE id=? AND account_id=?', (cal_id, g.account['id'])).fetchone()
    if not cal:
        c.close()
        return err('Not found', 404)
    try:
        v = calendar_values(d, cal)
    except ValueError as e:
        c.close()
        return err(str(e))
    if 'slug' in v and v['slug'] != cal['slug']:
        if c.execute('SELECT 1 FROM calendars WHERE slug=? AND id!=?', (v['slug'], cal_id)).fetchone():
            c.close()
            return err('That booking link is taken — try another')
    if v:
        c.execute(f"UPDATE calendars SET {','.join(k + '=?' for k in v)} WHERE id=?", list(v.values()) + [cal_id])
        c.commit()
        google_cache_clear()
    row = calendar_dict(c.execute('SELECT * FROM calendars WHERE id=?', (cal_id,)).fetchone())
    c.close()
    return jsonify({'calendar': row})


@app.delete('/api/calendars/<int:cal_id>')
@require_auth
def delete_calendar(cal_id):
    c = db()
    if not c.execute('SELECT 1 FROM calendars WHERE id=? AND account_id=?', (cal_id, g.account['id'])).fetchone():
        c.close()
        return err('Not found', 404)
    c.execute('DELETE FROM appointments WHERE calendar_id=?', (cal_id,))
    c.execute('DELETE FROM calendars WHERE id=?', (cal_id,))
    c.commit()
    c.close()
    return jsonify({'ok': True})


APPT_SELECT = ('SELECT a.*, ct.name AS contact_name, ct.phone AS contact_phone, ct.email AS contact_email, cal.name AS calendar_name '
               'FROM appointments a JOIN contacts ct ON ct.id=a.contact_id JOIN calendars cal ON cal.id=a.calendar_id ')
APPT_STATUSES = ('confirmed', 'cancelled', 'showed', 'noshow')


@app.get('/api/appointments')
@require_auth
def list_appointments():
    sql = APPT_SELECT + 'WHERE a.account_id=?'
    params = [g.account['id']]
    if request.args.get('calendar_id'):
        sql += ' AND a.calendar_id=?'
        params.append(request.args['calendar_id'])
    if request.args.get('contact_id'):
        sql += ' AND a.contact_id=?'
        params.append(request.args['contact_id'])
    frm, to = parse_iso(request.args.get('from')), parse_iso(request.args.get('to'))
    if frm:
        sql += ' AND a.end_at>=?'
        params.append(to_iso(frm))
    if to:
        sql += ' AND a.start_at<?'
        params.append(to_iso(to))
    if request.args.get('status') in APPT_STATUSES:
        sql += ' AND a.status=?'
        params.append(request.args['status'])
    sql += ' ORDER BY a.start_at ' + ('DESC' if request.args.get('order') == 'desc' else 'ASC') + ' LIMIT 1000'
    c = db()
    rows = [dict(r) for r in c.execute(sql, params)]
    c.close()
    return jsonify({'appointments': rows})


def book_appointment(c, account, cal, contact_id, start, title='', notes='', source='manual', allow_conflict=False):
    """Validates the slot inside the caller's transaction and inserts. Returns appointment id."""
    end = start + timedelta(minutes=int(cal['duration'] or 30))
    if not allow_conflict:
        busy = busy_intervals(c, cal['id'], start, end, cal['buffer_minutes'])
        if any(start < be and end > bs for bs, be in busy):
            raise ValueError('That time was just taken — pick another slot')
    aid = c.execute('INSERT INTO appointments(account_id, calendar_id, contact_id, title, start_at, end_at, status, notes, source, cancel_token, created_at, updated_at) '
                    "VALUES (?, ?, ?, ?, ?, ?, 'confirmed', ?, ?, ?, ?, ?)", (account['id'], cal['id'], contact_id, title or cal['name'], to_iso(start), to_iso(end),
                                                                            notes, source, secrets.token_urlsafe(16), now_iso(), now_iso())).lastrowid
    local = start.astimezone(cal_tz(cal, account))
    log_activity(c, contact_id, account['id'], 'appointment', f"Booked: {cal['name']} on {local.strftime('%a %b %d %I:%M %p %Z')}")
    c.execute('UPDATE contacts SET last_activity_at=? WHERE id=?', (now_iso(), contact_id))
    return aid


def after_booking(account, cal, contact_id, appt_id):
    """Confirmation SMS, owner notification, workflows. Runs outside the booking transaction."""
    if cal['confirmation_sms']:
        try:
            deliver_sms(account, contact_id, cal['confirmation_sms'], source='booking confirmation')
        except Exception:
            traceback.print_exc()
    if cal['notify_owner']:
        c = db()
        owner = account_owner(c, account['id'])
        ct = c.execute('SELECT * FROM contacts WHERE id=?', (contact_id,)).fetchone()
        a = c.execute('SELECT * FROM appointments WHERE id=?', (appt_id,)).fetchone()
        c.close()
        if owner and ct and a:
            local = parse_iso(a['start_at']).astimezone(cal_tz(cal, account))
            send_email(owner['email'], f"New booking: {ct['name'] or ct['phone'] or ct['email']} — {local.strftime('%a %b %d %I:%M %p')}",
                       f"{cal['name']}\n{local.strftime('%A, %B %d %Y at %I:%M %p %Z')}\n\nName: {ct['name']}\nPhone: {ct['phone']}\nEmail: {ct['email']}\nNotes: {a['notes']}\n\n{BASE_URL}/dashboard#/contacts/{contact_id}")
    google_sync_appointment(appt_id)
    trigger_workflows('appointment_booked', contact_id, account['id'], {'calendar_id': cal['id']})


@app.post('/api/appointments')
@require_auth
def create_appointment():
    d = req_json()
    aid = g.account['id']
    start = parse_iso(d.get('start_at'))
    if not start:
        return err('Pick a date and time')
    c = db()
    cal = c.execute('SELECT * FROM calendars WHERE id=? AND account_id=?', (d.get('calendar_id'), aid)).fetchone()
    if not cal:
        c.close()
        return err('Calendar not found')
    if not own_contact(c, d.get('contact_id')):
        c.close()
        return err('Pick a contact')
    try:
        c.execute('BEGIN IMMEDIATE')
        appt_id = book_appointment(c, g.account, cal, int(d['contact_id']), start, str(d.get('title') or ''), str(d.get('notes') or ''), 'manual',
                                   allow_conflict=bool(d.get('allow_conflict')))
        c.commit()
    except ValueError as e:
        c.rollback()
        c.close()
        return err(str(e), 409)
    c.close()
    if d.get('send_confirmation', True):
        threading.Thread(target=after_booking, args=(g.account, cal, int(d['contact_id']), appt_id), daemon=True).start()
    else:
        google_sync_async(appt_id)
        trigger_workflows('appointment_booked', int(d['contact_id']), aid, {'calendar_id': cal['id']})
    return jsonify({'id': appt_id}), 201


@app.patch('/api/appointments/<int:appt_id>')
@require_auth
def update_appointment(appt_id):
    d = req_json()
    aid = g.account['id']
    c = db()
    a = c.execute('SELECT * FROM appointments WHERE id=? AND account_id=?', (appt_id, aid)).fetchone()
    if not a:
        c.close()
        return err('Not found', 404)
    cal = c.execute('SELECT * FROM calendars WHERE id=?', (a['calendar_id'],)).fetchone()
    sets, vals = ['updated_at=?'], [now_iso()]
    status_changed = None
    if 'status' in d and d['status'] != a['status']:
        if d['status'] not in APPT_STATUSES:
            c.close()
            return err('Bad status')
        sets.append('status=?')
        vals.append(d['status'])
        status_changed = d['status']
        log_activity(c, a['contact_id'], aid, 'appointment', f"Appointment marked {d['status']}")
    if d.get('start_at'):
        start = parse_iso(d['start_at'])
        if not start:
            c.close()
            return err('Bad date')
        end = start + timedelta(minutes=int(cal['duration'] or 30))
        if not d.get('allow_conflict'):
            busy = busy_intervals(c, cal['id'], start, end, cal['buffer_minutes'], exclude_id=appt_id)
            if any(start < be and end > bs for bs, be in busy):
                c.close()
                return err('That time overlaps another appointment', 409)
        sets += ['start_at=?', 'end_at=?']
        vals += [to_iso(start), to_iso(end)]
        log_activity(c, a['contact_id'], aid, 'appointment', 'Appointment rescheduled to ' + start.astimezone(cal_tz(cal, g.account)).strftime('%a %b %d %I:%M %p %Z'))
    for k in ('title', 'notes'):
        if k in d:
            sets.append(f'{k}=?')
            vals.append(str(d[k] or '')[:2000])
    c.execute(f"UPDATE appointments SET {','.join(sets)} WHERE id=?", vals + [appt_id])
    c.commit()
    c.close()
    if status_changed or d.get('start_at') or 'notes' in d or 'title' in d:
        google_sync_async(appt_id)
    if status_changed:
        trigger_workflows('appointment_status_changed', a['contact_id'], aid, {'calendar_id': a['calendar_id'], 'status': status_changed})
    return jsonify({'ok': True})


@app.delete('/api/appointments/<int:appt_id>')
@require_auth
def delete_appointment(appt_id):
    c = db()
    a = c.execute('SELECT a.google_event_id, cal.google_connection_id, cal.google_calendar_id FROM appointments a JOIN calendars cal ON cal.id=a.calendar_id WHERE a.id=? AND a.account_id=?',
                  (appt_id, g.account['id'])).fetchone()
    n = c.execute('DELETE FROM appointments WHERE id=? AND account_id=?', (appt_id, g.account['id'])).rowcount
    c.commit()
    c.close()
    if a and a['google_event_id'] and a['google_connection_id']:
        google_sync_async(None, delete_event_id=a['google_event_id'], conn_id=a['google_connection_id'], gcal=a['google_calendar_id'])
    return jsonify({'ok': True}) if n else err('Not found', 404)


@app.get('/api/calendars/<int:cal_id>/slots')
@require_auth
def calendar_slots_admin(cal_id):
    c = db()
    cal = c.execute('SELECT * FROM calendars WHERE id=? AND account_id=?', (cal_id, g.account['id'])).fetchone()
    if not cal:
        c.close()
        return err('Not found', 404)
    slots = compute_slots(c, cal, g.account)
    c.close()
    return jsonify({'slots': slots})


def public_calendar(c, slug):
    cal = c.execute('SELECT * FROM calendars WHERE slug=? AND active=1', (slug,)).fetchone()
    if not cal:
        return None, None
    acct = c.execute('SELECT * FROM accounts WHERE id=? AND active=1', (cal['account_id'],)).fetchone()
    return (cal, acct) if acct else (None, None)


@app.get('/api/public/calendars/<slug>')
def public_calendar_info(slug):
    c = db()
    cal, acct = public_calendar(c, slug)
    if not cal:
        c.close()
        return _cors(jsonify({'error': 'Calendar not found'})), 404
    slots = compute_slots(c, cal, acct)
    tz = cal_tz(cal, acct)
    c.close()
    return _cors(jsonify({'name': cal['name'], 'business': acct['name'], 'description': cal['description'], 'duration': cal['duration'],
                          'timezone': getattr(tz, 'key', 'UTC'), 'slots': slots}))


_book_lock = threading.Lock()


@app.route('/api/public/calendars/<slug>/book', methods=['POST', 'OPTIONS'])
def public_book(slug):
    if request.method == 'OPTIONS':
        return _cors(Response('', 204))
    d = request.get_json(silent=True) or request.form.to_dict()
    c = db()
    cal, acct = public_calendar(c, slug)
    if not cal:
        c.close()
        return _cors(jsonify({'error': 'Calendar not found'})), 404
    start = parse_iso(d.get('start_at'))
    if not start or to_iso(start) not in compute_slots(c, cal, acct):
        c.close()
        return _cors(jsonify({'error': 'That time is no longer available — please pick another slot'})), 409
    vals = {k: d.get(k) for k in ('first_name', 'last_name', 'phone', 'email') if d.get(k) is not None}
    try:
        cols, _ = contact_columns(vals, strict=True)
    except ValueError as e:
        c.close()
        return _cors(jsonify({'error': str(e)})), 400
    if not cols.get('first_name') or not (cols.get('phone') or cols.get('email')):
        c.close()
        return _cors(jsonify({'error': 'Enter your name and a phone number or email'})), 400
    with _book_lock:
        try:
            c.execute('BEGIN IMMEDIATE')
            existing = find_duplicate(c, acct['id'], cols.get('phone'), cols.get('email'))
            if existing:
                update_contact_row(c, existing, cols, only_fill=True)
                contact_id = existing['id']
                created = False
            else:
                cols['source'] = f"booking: {cal['name']}"
                contact_id = insert_contact(c, acct['id'], cols)
                log_activity(c, contact_id, acct['id'], 'created', f"Created from booking page ({cal['name']})")
                created = True
            appt_id = book_appointment(c, acct, cal, contact_id, start, notes=str(d.get('notes') or '')[:2000], source='booking page')
            token = c.execute('SELECT cancel_token FROM appointments WHERE id=?', (appt_id,)).fetchone()[0]
            c.commit()
        except ValueError as e:
            c.rollback()
            c.close()
            return _cors(jsonify({'error': str(e)})), 409
    c.close()
    if created:
        trigger_workflows('contact_created', contact_id, acct['id'])
    threading.Thread(target=after_booking, args=(acct, cal, contact_id, appt_id), daemon=True).start()
    local = start.astimezone(cal_tz(cal, acct))
    return _cors(jsonify({'ok': True, 'appointment_id': appt_id, 'when': local.strftime('%A, %B %d, %Y at %I:%M %p %Z'),
                          'manage_url': f"{BASE_URL or request.host_url.rstrip('/')}/appointments/{token}"}))


BOOK_HTML = r"""<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Book — {{ name }}</title>
<style>*{box-sizing:border-box;margin:0;padding:0}body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#f4f5f8;color:#1d2230}.wrap{max-width:880px;margin:30px auto;padding:0 14px}.card{background:#fff;border-radius:14px;box-shadow:0 4px 24px #0001;overflow:hidden;display:grid;grid-template-columns:260px 1fr}.side{padding:26px;border-right:1px solid #eee;background:#fafbfd}.side h1{font-size:21px;margin:6px 0}.muted{color:#6b7385;font-size:14px}.main{padding:24px;min-width:0}.days{display:flex;gap:8px;overflow-x:auto;padding-bottom:6px}.day{flex:0 0 auto;border:1px solid #dde1ea;border-radius:10px;padding:8px 12px;cursor:pointer;text-align:center;min-width:72px;background:#fff}.day b{display:block;font-size:18px}.day.sel{border-color:#6d4ef0;background:#6d4ef0;color:#fff}.slots{display:grid;grid-template-columns:repeat(auto-fill,minmax(110px,1fr));gap:8px;margin-top:16px}.slot{border:1px solid #6d4ef0;color:#6d4ef0;border-radius:8px;padding:10px;text-align:center;cursor:pointer;font-weight:600;background:#fff}.slot:hover,.slot.sel{background:#6d4ef0;color:#fff}input,textarea{width:100%;padding:11px;border:1px solid #d6dae3;border-radius:8px;font-size:15px;margin-top:4px;font-family:inherit}label{display:block;margin-top:12px;font-size:13px;color:#4b5263;font-weight:600}.row{display:grid;grid-template-columns:1fr 1fr;gap:10px}button{margin-top:16px;width:100%;padding:13px;border:0;border-radius:9px;background:#6d4ef0;color:#fff;font-size:16px;font-weight:700;cursor:pointer}button:disabled{opacity:.6}.err{color:#c62828;margin-top:10px}.ok{text-align:center;padding:40px 10px}.ok h2{color:#2e7d32;margin-bottom:10px}@media(max-width:700px){.card{grid-template-columns:1fr}.side{border-right:0;border-bottom:1px solid #eee}}</style></head><body>
<div class="wrap"><div class="card"><div class="side"><div class="muted">{{ business }}</div><h1>{{ name }}</h1><div class="muted">⏱ {{ duration }} minutes</div>{% if description %}<p class="muted" style="margin-top:12px;white-space:pre-wrap">{{ description }}</p>{% endif %}<p class="muted" style="margin-top:14px" id="tzl"></p></div>
<div class="main" id="main"><div class="muted">Loading available times…</div></div></div></div>
<script>
const SLUG={{ slug|tojson }};let D=null,selDay=null,selSlot=null;
const tz=Intl.DateTimeFormat().resolvedOptions().timeZone;document.getElementById('tzl').textContent='Times shown in '+tz.replace('_',' ');
const fmtT=s=>new Date(s).toLocaleTimeString([], {hour:'numeric',minute:'2-digit'});
const dkey=s=>{const d=new Date(s);return d.getFullYear()+'-'+(d.getMonth()+1)+'-'+d.getDate()};
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
async function load(){const r=await fetch('/api/public/calendars/'+encodeURIComponent(SLUG));D=await r.json();if(!r.ok){main.innerHTML='<div class="err">'+esc(D.error)+'</div>';return}render()}
function render(){const groups={};D.slots.forEach(s=>{(groups[dkey(s)]=groups[dkey(s)]||[]).push(s)});const keys=Object.keys(groups);
if(!keys.length){main.innerHTML='<div class="muted">No times are available right now. Please check back later.</div>';return}
if(!selDay||!groups[selDay])selDay=keys[0];
main.innerHTML='<div class="muted" style="margin-bottom:10px">Select a day</div><div class="days">'+keys.map(k=>{const d=new Date(groups[k][0]);return '<div class="day '+(k===selDay?'sel':'')+'" onclick="selDay=\''+k+'\';selSlot=null;render()">'+d.toLocaleDateString([], {weekday:'short'})+'<b>'+d.getDate()+'</b>'+d.toLocaleDateString([], {month:'short'})+'</div>'}).join('')+'</div>'+
'<div class="slots">'+groups[selDay].map(s=>'<div class="slot '+(s===selSlot?'sel':'')+'" onclick="pick(\''+s+'\')">'+fmtT(s)+'</div>').join('')+'</div>'+(selSlot?form():'')}
function pick(s){selSlot=s;render();document.getElementById('fn').focus()}
function form(){const d=new Date(selSlot);return '<div style="margin-top:22px;border-top:1px solid #eee;padding-top:16px"><b>'+d.toLocaleDateString([], {weekday:'long',month:'long',day:'numeric'})+' at '+fmtT(selSlot)+'</b><div class="row"><div><label>First name *</label><input id="fn"></div><div><label>Last name</label><input id="ln"></div></div><div class="row"><div><label>Phone *</label><input id="ph" type="tel"></div><div><label>Email</label><input id="em" type="email"></div></div><label>Anything we should know?</label><textarea id="nt" rows="3"></textarea><button id="bk" onclick="book()">Confirm booking</button><div class="err" id="er"></div><p class="muted" style="font-size:12px;margin-top:10px">By booking you agree to receive text messages about your appointment. Reply STOP to opt out.</p></div>'}
async function book(){const b=document.getElementById('bk');b.disabled=true;const body={start_at:selSlot,first_name:fn.value.trim(),last_name:ln.value.trim(),phone:ph.value.trim(),email:em.value.trim(),notes:nt.value.trim()};
const r=await fetch('/api/public/calendars/'+encodeURIComponent(SLUG)+'/book',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});const d=await r.json();
if(r.ok){main.innerHTML='<div class="ok"><h2>✓ You\'re booked!</h2><p>'+esc(new Date(selSlot).toLocaleString([], {weekday:'long',month:'long',day:'numeric',hour:'numeric',minute:'2-digit'}))+'</p><p class="muted" style="margin-top:14px">Need to cancel? <a href="'+esc(d.manage_url)+'">Manage your appointment</a></p></div>'}
else{document.getElementById('er').textContent=d.error||'Booking failed';b.disabled=false;if(r.status===409){selSlot=null;await load()}}}
load();
</script></body></html>"""

MANAGE_HTML = r"""<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Your appointment</title>
<style>body{font-family:system-ui,sans-serif;background:#f4f5f8;color:#1d2230;margin:0}.c{max-width:460px;margin:60px auto;background:#fff;border-radius:14px;padding:30px;box-shadow:0 4px 24px #0001;text-align:center}button{padding:12px 20px;border:0;border-radius:8px;background:#c62828;color:#fff;font-weight:700;cursor:pointer;font-size:15px}.m{color:#6b7385}</style></head><body><div class="c">
<div class="m">{{ business }}</div><h2>{{ title }}</h2><p>{{ when }}</p>
{% if status == 'cancelled' %}<p style="color:#c62828;font-weight:700">This appointment is cancelled.</p>{% if book_url %}<p><a href="{{ book_url }}">Book a new time</a></p>{% endif %}
{% elif past %}<p class="m">This appointment has already happened.</p>
{% else %}<form method="post"><button>Cancel appointment</button></form>{% if book_url %}<p class="m" style="margin-top:16px">Want a different time? Cancel, then <a href="{{ book_url }}">book again</a>.</p>{% endif %}{% endif %}
</div></body></html>"""


@app.get('/book/<slug>')
def booking_page(slug):
    c = db()
    cal, acct = public_calendar(c, slug)
    c.close()
    if not cal:
        return Response('<h2 style="font-family:sans-serif;text-align:center;margin-top:60px">This booking page is not available.</h2>', 404, mimetype='text/html')
    return render_template_string(BOOK_HTML, name=cal['name'], business=acct['name'], duration=cal['duration'], description=cal['description'], slug=slug)


@app.route('/appointments/<token>', methods=['GET', 'POST'])
def manage_appointment(token):
    c = db()
    a = c.execute('SELECT a.*, cal.name AS cal_name, cal.slug, cal.timezone AS ctz, cal.active FROM appointments a JOIN calendars cal ON cal.id=a.calendar_id WHERE a.cancel_token=?', (token,)).fetchone()
    if not a:
        c.close()
        return Response('<h2 style="font-family:sans-serif;text-align:center;margin-top:60px">Appointment not found.</h2>', 404, mimetype='text/html')
    acct = c.execute('SELECT * FROM accounts WHERE id=?', (a['account_id'],)).fetchone()
    start = parse_iso(a['start_at'])
    past = start < now_dt()
    status = a['status']
    if request.method == 'POST' and status != 'cancelled' and not past:
        c.execute("UPDATE appointments SET status='cancelled', updated_at=? WHERE id=?", (now_iso(), a['id']))
        log_activity(c, a['contact_id'], a['account_id'], 'appointment', 'Appointment cancelled by contact')
        c.commit()
        status = 'cancelled'
        google_sync_async(a['id'])
        trigger_workflows('appointment_status_changed', a['contact_id'], a['account_id'], {'calendar_id': a['calendar_id'], 'status': 'cancelled'})
    c.close()
    local = start.astimezone(cal_tz({'timezone': a['ctz']}, acct))
    return render_template_string(MANAGE_HTML, business=acct['name'], title=a['title'] or a['cal_name'], when=local.strftime('%A, %B %d, %Y at %I:%M %p %Z'),
                                  status=status, past=past, book_url=f"/book/{a['slug']}" if a['active'] else '')

# =====================================================================
# Email unsubscribe + open tracking
# =====================================================================

UNSUB_HTML = """<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Unsubscribe</title></head>
<body style="font-family:system-ui,sans-serif;background:#f4f5f8;margin:0"><div style="max-width:440px;margin:60px auto;background:#fff;border-radius:14px;padding:30px;text-align:center;box-shadow:0 4px 24px #0001">
{% if done %}<h2>You're unsubscribed</h2><p style="color:#6b7385">You won't receive more emails from {{ business }}.</p>
{% else %}<h2>Unsubscribe</h2><p style="color:#6b7385">Stop receiving emails from {{ business }}?</p><form method="post"><button style="padding:12px 22px;border:0;border-radius:8px;background:#6d4ef0;color:#fff;font-weight:700;font-size:15px;cursor:pointer">Unsubscribe</button></form>{% endif %}
</div></body></html>"""


@app.route('/u/<int:contact_id>/<sig>', methods=['GET', 'POST'])
def unsubscribe(contact_id, sig):
    if not hmac.compare_digest(sig, sign_token('unsub', contact_id)):
        return Response('Invalid link', 404)
    c = db()
    ct = c.execute('SELECT * FROM contacts WHERE id=?', (contact_id,)).fetchone()
    if not ct:
        c.close()
        return Response('Invalid link', 404)
    acct = c.execute('SELECT name FROM accounts WHERE id=?', (ct['account_id'],)).fetchone()
    done = bool(ct['email_dnd'])
    if request.method == 'POST' and not done:
        c.execute('UPDATE contacts SET email_dnd=1, updated_at=? WHERE id=?', (now_iso(), contact_id))
        log_activity(c, contact_id, ct['account_id'], 'dnd', 'Unsubscribed from email')
        c.commit()
        done = True
        c.close()
        trigger_workflows('email_unsubscribed', contact_id, ct['account_id'])
        if request.form.get('List-Unsubscribe') == 'One-Click':
            return Response('', 200)
    else:
        c.close()
    return render_template_string(UNSUB_HTML, done=done, business=acct['name'] if acct else 'us')


_PIXEL = bytes.fromhex('47494638396101000100800000000000ffffff21f90401000000002c00000000010001000002024401003b')


@app.get('/e/o/<int:mid>/<sig>.gif')
def email_open(mid, sig):
    if hmac.compare_digest(sig, sign_token('open', mid)):
        c = db()
        c.execute("UPDATE messages SET opened_at=? WHERE id=? AND COALESCE(opened_at,'')=''", (now_iso(), mid))
        c.commit()
        c.close()
    resp = Response(_PIXEL, mimetype='image/gif')
    resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate'
    return resp


@app.post('/api/contacts/<int:contact_id>/email')
@require_auth
def email_contact(contact_id):
    d = req_json()
    c = db()
    ok = own_contact(c, contact_id)
    c.close()
    if not ok:
        return err('Not found', 404)
    if not str(d.get('body', '')).strip():
        return err('Email body is empty')
    r = deliver_email(g.account, contact_id, str(d.get('subject', '')), str(d.get('body', '')), user=g.user)
    if not r['ok']:
        return err(r['error'], 400 if r.get('skipped') else 502)
    return jsonify({'ok': True})

# =====================================================================
# Duplicate detection + contact merge
# =====================================================================

MERGE_COLS = [k for k in STD_KEYS if k != 'name']


def merge_contacts(c, account_id, primary_id, other_ids):
    primary = c.execute('SELECT * FROM contacts WHERE id=? AND account_id=?', (primary_id, account_id)).fetchone()
    if not primary:
        raise ValueError('Primary contact not found')
    others = [c.execute('SELECT * FROM contacts WHERE id=? AND account_id=?', (i, account_id)).fetchone() for i in other_ids if int(i) != int(primary_id)]
    others = [o for o in others if o]
    if not others:
        raise ValueError('Pick at least one other contact to merge')
    p = dict(primary)
    cf = jloads(p['custom_fields'], {})
    for o in others:
        for k in MERGE_COLS:
            if not (p.get(k) or '') and (o[k] or ''):
                p[k] = o[k]
        for k, v in jloads(o['custom_fields'], {}).items():
            if cf.get(k) in (None, '') and v not in (None, ''):
                cf[k] = v
        p['dnd'] = max(p['dnd'] or 0, o['dnd'] or 0)
        p['email_dnd'] = max(p['email_dnd'] or 0, o['email_dnd'] or 0)
        if (o['created_at'] or '') and o['created_at'] < (p['created_at'] or '9'):
            p['created_at'] = o['created_at']
        oid = o['id']
        c.execute('INSERT OR IGNORE INTO contact_tags(contact_id, tag_id) SELECT ?, tag_id FROM contact_tags WHERE contact_id=?', (primary_id, oid))
        c.execute('DELETE FROM contact_tags WHERE contact_id=?', (oid,))
        for t in ('notes', 'tasks', 'activity_log', 'campaign_contacts', 'workflow_enrollments', 'opportunities', 'appointments'):
            c.execute(f'UPDATE {t} SET contact_id=? WHERE contact_id=?', (primary_id, oid))
        pconv = c.execute('SELECT * FROM conversations WHERE contact_id=? AND account_id=?', (primary_id, account_id)).fetchone()
        for oconv in c.execute('SELECT * FROM conversations WHERE contact_id=?', (oid,)).fetchall():
            if pconv:
                c.execute('UPDATE messages SET conversation_id=? WHERE conversation_id=?', (pconv['id'], oconv['id']))
                c.execute('DELETE FROM conversations WHERE id=?', (oconv['id'],))
            else:
                c.execute('UPDATE conversations SET contact_id=? WHERE id=?', (primary_id, oconv['id']))
                pconv = oconv
        if pconv:
            last = c.execute('SELECT * FROM messages WHERE conversation_id=? ORDER BY sent_at DESC, id DESC LIMIT 1', (pconv['id'],)).fetchone()
            if last:
                c.execute('UPDATE conversations SET last_message=?, last_direction=?, last_at=?, unread=(SELECT unread FROM conversations WHERE id=?) WHERE id=?',
                          (last['body'] if last['channel'] != 'email' else f"✉ {last['subject']}", last['direction'], last['sent_at'], pconv['id'], pconv['id']))
        log_activity(c, primary_id, account_id, 'merged', f"Merged with {o['name'] or o['phone'] or o['email'] or '#' + str(oid)}")
        c.execute('DELETE FROM contacts WHERE id=?', (oid,))
    first, last = p.get('first_name') or '', p.get('last_name') or ''
    name = f'{first} {last}'.strip() or p.get('name') or ''
    c.execute(f"UPDATE contacts SET {','.join(k + '=?' for k in MERGE_COLS)}, name=?, custom_fields=?, dnd=?, email_dnd=?, created_at=?, updated_at=? WHERE id=?",
              [p.get(k) or '' for k in MERGE_COLS] + [name, json.dumps(cf), p['dnd'] or 0, p['email_dnd'] or 0, p['created_at'], now_iso(), primary_id])
    sync_tag_text(c, account_id, [primary_id])
    return len(others)


@app.get('/api/contacts/duplicates')
@require_auth
def find_duplicates():
    aid = g.account['id']
    c = db()
    groups, seen = [], set()
    for kind, col in (('phone', 'phone'), ('email', 'email'), ('name', "lower(trim(name))")):
        extra = " AND length(trim(name))>3" if kind == 'name' else ''
        keys = c.execute(f"SELECT {col} AS k, COUNT(*) n FROM contacts WHERE account_id=? AND COALESCE({col},'')!=''{extra} GROUP BY {col} HAVING n>1 ORDER BY n DESC LIMIT 300", (aid,)).fetchall()
        for k in keys:
            rows = c.execute(f'SELECT * FROM contacts WHERE account_id=? AND {col}=? ORDER BY created_at, id LIMIT 20', (aid, k['k'])).fetchall()
            ids = tuple(sorted(r['id'] for r in rows))
            if ids in seen:
                continue
            seen.add(ids)
            tmap = contact_tag_map(c, [r['id'] for r in rows])
            groups.append({'match': kind, 'value': k['k'], 'contacts': [contact_dict(r, tmap[r['id']]) for r in rows]})
    c.close()
    return jsonify({'groups': groups})


@app.post('/api/contacts/merge')
@require_auth
def merge_api():
    d = req_json()
    aid = g.account['id']
    c = db()
    try:
        c.execute('BEGIN IMMEDIATE')
        if d.get('groups'):  # [{primary_id, ids}]
            n = 0
            for grp in d['groups']:
                n += merge_contacts(c, aid, int(grp['primary_id']), [int(x) for x in grp.get('ids', [])])
        else:
            n = merge_contacts(c, aid, int(d.get('primary_id') or 0), [int(x) for x in d.get('ids', [])])
        c.commit()
    except (ValueError, TypeError, KeyError) as e:
        c.rollback()
        c.close()
        return err(str(e) or 'Bad request')
    c.close()
    return jsonify({'ok': True, 'merged': n})



# =====================================================================
# Google Calendar integration (OAuth 2.0, two-way: busy times block slots, bookings create events)
# =====================================================================

GOOGLE_AUTH_URL = 'https://accounts.google.com/o/oauth2/v2/auth'
GOOGLE_TOKEN_URL = 'https://oauth2.googleapis.com/token'
GOOGLE_REVOKE_URL = 'https://oauth2.googleapis.com/revoke'
GOOGLE_USERINFO_URL = 'https://openidconnect.googleapis.com/v1/userinfo'
GOOGLE_CAL_API = 'https://www.googleapis.com/calendar/v3'
GOOGLE_SCOPES = 'openid email https://www.googleapis.com/auth/calendar.events https://www.googleapis.com/auth/calendar.readonly'


class GoogleError(Exception):
    pass


def _g_http(method, url, **kw):
    """Single HTTP entry point for Google calls (patched in tests)."""
    kw.setdefault('timeout', 15)
    return requests.request(method, url, **kw)


def config_get(key, default=''):
    c = db()
    r = c.execute('SELECT value FROM app_config WHERE key=?', (key,)).fetchone()
    c.close()
    return r['value'] if r else default


def config_set(c, key, value):
    c.execute('INSERT INTO app_config(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key, value))


def google_client():
    cid = os.environ.get('GOOGLE_CLIENT_ID') or config_get('google_client_id')
    sec = os.environ.get('GOOGLE_CLIENT_SECRET') or config_get('google_client_secret')
    return (cid, sec) if cid and sec else (None, None)


def google_redirect_uri():
    return (BASE_URL or request.host_url.rstrip('/')) + '/oauth/google/callback'


def is_agency_admin():
    if not getattr(g, 'user', None) or not g.user['is_admin']:
        return False
    c = db()
    home = c.execute('SELECT parent_account_id FROM accounts WHERE id=?', (g.home_id,)).fetchone()
    c.close()
    return bool(home) and not home['parent_account_id']


def google_token(conn_id):
    """Returns a valid access token for a connection, refreshing it when needed."""
    c = db()
    conn = c.execute('SELECT * FROM google_connections WHERE id=?', (conn_id,)).fetchone()
    if not conn:
        c.close()
        raise GoogleError('Google connection not found')
    exp = parse_iso(conn['token_expires_at'])
    if conn['access_token'] and exp and exp > now_dt() + timedelta(seconds=90):
        c.close()
        return conn['access_token']
    cid, sec = google_client()
    if not cid:
        c.close()
        raise GoogleError('Google integration is not configured')
    if not conn['refresh_token']:
        c.close()
        raise GoogleError('Reconnect Google Calendar (no refresh token)')
    r = _g_http('POST', GOOGLE_TOKEN_URL, data={'client_id': cid, 'client_secret': sec, 'refresh_token': conn['refresh_token'], 'grant_type': 'refresh_token'})
    d = r.json() if r.content else {}
    if r.status_code != 200 or 'access_token' not in d:
        msg = d.get('error_description') or d.get('error') or f'HTTP {r.status_code}'
        if d.get('error') == 'invalid_grant':
            c.execute("UPDATE google_connections SET status='error', error=? WHERE id=?", ('Access was revoked or expired — reconnect Google Calendar', conn_id))
            c.commit()
        c.close()
        raise GoogleError(f'Google token refresh failed: {msg}')
    exp = now_dt() + timedelta(seconds=int(d.get('expires_in', 3600)))
    c.execute("UPDATE google_connections SET access_token=?, token_expires_at=?, status='active', error='' WHERE id=?", (d['access_token'], to_iso(exp), conn_id))
    c.commit()
    c.close()
    return d['access_token']


def google_api(conn_id, method, path, **kw):
    tok = google_token(conn_id)
    headers = kw.pop('headers', {})
    headers['Authorization'] = f'Bearer {tok}'
    r = _g_http(method, GOOGLE_CAL_API + path, headers=headers, **kw)
    if r.status_code == 410 or (method == 'DELETE' and r.status_code == 404):
        return {}
    if r.status_code >= 400:
        try:
            msg = r.json().get('error', {}).get('message') or r.text[:200]
        except Exception:
            msg = r.text[:200]
        raise GoogleError(f'Google Calendar error ({r.status_code}): {msg}')
    return r.json() if r.content else {}


_gbusy_cache = {}
_gbusy_lock = threading.Lock()


def google_busy(cal, start, end):
    """Busy intervals from the linked Google Calendar. Fails open (returns []) so the booking page never breaks."""
    try:
        conn_id = cal['google_connection_id']
        if not conn_id or not cal['google_check_busy']:
            return []
        gcal = cal['google_calendar_id'] or 'primary'
    except (IndexError, KeyError):
        return []
    key = (conn_id, gcal, to_iso(start)[:13], to_iso(end)[:10])
    with _gbusy_lock:
        hit = _gbusy_cache.get(key)
        if hit and hit[0] > time.time():
            return hit[1]
    try:
        d = google_api(conn_id, 'POST', '/freeBusy', json={'timeMin': to_iso(start), 'timeMax': to_iso(end), 'items': [{'id': gcal}]})
        cal_d = (d.get('calendars') or {}).get(gcal) or {}
        if cal_d.get('errors'):
            raise GoogleError(str(cal_d['errors'])[:200])
        busy = [(parse_iso(b['start']), parse_iso(b['end'])) for b in cal_d.get('busy', []) if parse_iso(b.get('start')) and parse_iso(b.get('end'))]
    except Exception as e:
        print(f'[GOOGLE] freeBusy failed for calendar {cal["id"]}: {e}')
        busy = []
    with _gbusy_lock:
        if len(_gbusy_cache) > 500:
            _gbusy_cache.clear()
        _gbusy_cache[key] = (time.time() + 60, busy)
    return busy


def google_cache_clear():
    with _gbusy_lock:
        _gbusy_cache.clear()


def google_sync_appointment(appt_id, delete_event_id=None, conn_id=None, gcal=None):
    """Create / update / delete the Google event for an appointment. Safe to call from a thread."""
    try:
        if delete_event_id:
            if conn_id:
                google_api(conn_id, 'DELETE', f"/calendars/{requests.utils.quote(gcal or 'primary', safe='')}/events/{delete_event_id}")
            return
        c = db()
        a = c.execute('SELECT * FROM appointments WHERE id=?', (appt_id,)).fetchone()
        cal = c.execute('SELECT * FROM calendars WHERE id=?', (a['calendar_id'],)).fetchone() if a else None
        if not a or not cal or not cal['google_connection_id']:
            c.close()
            return
        ct = c.execute('SELECT * FROM contacts WHERE id=?', (a['contact_id'],)).fetchone()
        acct = c.execute('SELECT * FROM accounts WHERE id=?', (a['account_id'],)).fetchone()
        c.close()
        gcal_id = requests.utils.quote(cal['google_calendar_id'] or 'primary', safe='')
        cid = cal['google_connection_id']
        if a['status'] == 'cancelled':
            if a['google_event_id']:
                google_api(cid, 'DELETE', f"/calendars/{gcal_id}/events/{a['google_event_id']}")
                c = db()
                c.execute("UPDATE appointments SET google_event_id='', google_sync_error='' WHERE id=?", (appt_id,))
                c.commit()
                c.close()
            return
        tzname = getattr(cal_tz(cal, acct), 'key', 'UTC')
        who = (ct['name'] or ct['phone'] or ct['email'] or 'Contact') if ct else 'Contact'
        lines = [f'Booked via {acct["name"] if acct else "KoldEmail CRM"}', '']
        if ct:
            lines += [x for x in [f"Name: {ct['name']}" if ct['name'] else '', f"Phone: {ct['phone']}" if ct['phone'] else '', f"Email: {ct['email']}" if ct['email'] else ''] if x]
        if a['notes']:
            lines += ['', f"Notes: {a['notes']}"]
        if BASE_URL:
            lines += ['', f"{BASE_URL}/dashboard#/contacts/{a['contact_id']}"]
        body = {'summary': f"{a['title'] or cal['name']} — {who}", 'description': '\n'.join(lines),
                'start': {'dateTime': to_iso(parse_iso(a['start_at'])), 'timeZone': tzname},
                'end': {'dateTime': to_iso(parse_iso(a['end_at'])), 'timeZone': tzname},
                'extendedProperties': {'private': {'koldemail_appointment_id': str(appt_id)}}}
        if a['google_event_id']:
            ev = google_api(cid, 'PATCH', f"/calendars/{gcal_id}/events/{a['google_event_id']}", json=body)
            if not ev:  # event was deleted in Google — recreate
                ev = google_api(cid, 'POST', f'/calendars/{gcal_id}/events', json=body)
        else:
            ev = google_api(cid, 'POST', f'/calendars/{gcal_id}/events', json=body)
        c = db()
        c.execute("UPDATE appointments SET google_event_id=?, google_sync_error='' WHERE id=?", (ev.get('id', a['google_event_id']), appt_id))
        c.commit()
        c.close()
        google_cache_clear()
    except Exception as e:
        print(f'[GOOGLE] sync failed for appointment {appt_id}: {e}')
        if appt_id:
            c = db()
            c.execute('UPDATE appointments SET google_sync_error=? WHERE id=?', (str(e)[:300], appt_id))
            c.commit()
            c.close()


def google_sync_async(appt_id, **kw):
    threading.Thread(target=google_sync_appointment, args=(appt_id,), kwargs=kw, daemon=True).start()


def google_conn_dict(r):
    return {'id': r['id'], 'google_email': r['google_email'], 'status': r['status'], 'error': r['error'], 'created_at': r['created_at']}


@app.get('/api/integrations')
@require_auth
def integrations():
    cid, _ = google_client()
    c = db()
    conns = [google_conn_dict(r) for r in c.execute('SELECT * FROM google_connections WHERE account_id=? ORDER BY id', (g.account['id'],))]
    c.close()
    admin = is_agency_admin()
    return jsonify({'google': {'configured': bool(cid), 'can_configure': admin, 'from_env': bool(os.environ.get('GOOGLE_CLIENT_ID')),
                               'client_id': (cid or '') if admin else '', 'redirect_uri': google_redirect_uri(),
                               'javascript_origin': BASE_URL or request.host_url.rstrip('/'), 'connections': conns,
                               'can_connect': bool(getattr(g, 'user', None))}})


@app.put('/api/integrations/google/config')
@require_auth
def google_config():
    if not is_agency_admin():
        return err('Only an admin of the main (agency) account can change this', 403)
    d = req_json()
    cid = str(d.get('client_id', '')).strip()
    sec = str(d.get('client_secret', '')).strip()
    if not cid.endswith('.apps.googleusercontent.com'):
        return err('Client ID should end with .apps.googleusercontent.com')
    c = db()
    config_set(c, 'google_client_id', cid)
    if sec:
        config_set(c, 'google_client_secret', sec)
    elif not config_get('google_client_secret'):
        c.close()
        return err('Paste the client secret too')
    c.commit()
    c.close()
    return jsonify({'ok': True})


@app.get('/api/integrations/google/connect')
@require_auth
def google_connect():
    if not getattr(g, 'user', None):
        return err('Sign in to connect Google Calendar', 403)
    cid, _ = google_client()
    if not cid:
        return redirect('/dashboard?google_error=' + requests.utils.quote('Google Calendar is not set up yet') + '#/settings/integrations')
    nonce = secrets.token_urlsafe(12)
    session['google_oauth_nonce'] = nonce
    state = f"{g.account['id']}.{g.user['id']}.{nonce}.{sign_token('gstate', g.account['id'], g.user['id'], nonce)}"
    from urllib.parse import urlencode
    q = urlencode({'client_id': cid, 'redirect_uri': google_redirect_uri(), 'response_type': 'code', 'scope': GOOGLE_SCOPES,
                   'access_type': 'offline', 'prompt': 'consent', 'include_granted_scopes': 'true', 'state': state})
    return redirect(f'{GOOGLE_AUTH_URL}?{q}')


@app.get('/oauth/google/callback')
def google_callback():
    def back(msg=None, ok=False):
        q = 'google=connected' if ok else 'google_error=' + requests.utils.quote(msg or 'Google sign-in failed')
        return redirect(f'/dashboard?{q}#/settings/integrations')
    if request.args.get('error'):
        return back('Google access was not granted' if request.args['error'] == 'access_denied' else request.args['error'])
    try:
        aid, uid, nonce, sig = request.args.get('state', '').split('.', 3)
        aid, uid = int(aid), int(uid)
    except ValueError:
        return back('Invalid sign-in state — try again')
    if not hmac.compare_digest(sig, sign_token('gstate', aid, uid, nonce)) or session.get('google_oauth_nonce') != nonce or session.get('user_id') != uid:
        return back('Sign-in session expired — try connecting again')
    session.pop('google_oauth_nonce', None)
    cid, sec = google_client()
    if not cid:
        return back('Google Calendar is not set up yet')
    try:
        r = _g_http('POST', GOOGLE_TOKEN_URL, data={'code': request.args.get('code', ''), 'client_id': cid, 'client_secret': sec,
                                                     'redirect_uri': google_redirect_uri(), 'grant_type': 'authorization_code'})
        tok = r.json() if r.content else {}
        if r.status_code != 200 or 'access_token' not in tok:
            return back(tok.get('error_description') or tok.get('error') or 'Token exchange failed')
        scopes = tok.get('scope', '')
        if 'calendar.events' not in scopes:
            return back('Please tick the calendar permission boxes when connecting')
        ui = _g_http('GET', GOOGLE_USERINFO_URL, headers={'Authorization': f"Bearer {tok['access_token']}"})
        email = (ui.json() if ui.status_code == 200 else {}).get('email', '')
    except requests.RequestException as e:
        return back(f'Could not reach Google: {e}')
    c = db()
    user = c.execute('SELECT * FROM users WHERE id=? AND active=1', (uid,)).fetchone()
    if not user or aid not in accessible_account_ids(c, user['account_id']):
        c.close()
        return back('Not allowed for this account')
    exp = to_iso(now_dt() + timedelta(seconds=int(tok.get('expires_in', 3600))))
    existing = c.execute('SELECT * FROM google_connections WHERE account_id=? AND google_email=?', (aid, email)).fetchone() if email else None
    if existing:
        c.execute("UPDATE google_connections SET access_token=?, refresh_token=?, token_expires_at=?, status='active', error='', user_id=? WHERE id=?",
                  (tok['access_token'], tok.get('refresh_token') or existing['refresh_token'], exp, uid, existing['id']))
    else:
        c.execute('INSERT INTO google_connections(account_id, user_id, google_email, refresh_token, access_token, token_expires_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)',
                  (aid, uid, email, tok.get('refresh_token', ''), tok['access_token'], exp, now_iso()))
    c.commit()
    c.close()
    return back(ok=True)


@app.delete('/api/integrations/google/<int:conn_id>')
@require_auth
def google_disconnect(conn_id):
    c = db()
    conn = c.execute('SELECT * FROM google_connections WHERE id=? AND account_id=?', (conn_id, g.account['id'])).fetchone()
    if not conn:
        c.close()
        return err('Not found', 404)
    try:
        if conn['refresh_token'] or conn['access_token']:
            _g_http('POST', GOOGLE_REVOKE_URL, data={'token': conn['refresh_token'] or conn['access_token']}, timeout=8)
    except Exception:
        pass
    c.execute('UPDATE calendars SET google_connection_id=NULL WHERE google_connection_id=?', (conn_id,))
    c.execute('DELETE FROM google_connections WHERE id=?', (conn_id,))
    c.commit()
    c.close()
    google_cache_clear()
    return jsonify({'ok': True})


@app.get('/api/integrations/google/<int:conn_id>/calendars')
@require_auth
def google_calendars(conn_id):
    c = db()
    ok = c.execute('SELECT 1 FROM google_connections WHERE id=? AND account_id=?', (conn_id, g.account['id'])).fetchone()
    c.close()
    if not ok:
        return err('Not found', 404)
    try:
        d = google_api(conn_id, 'GET', '/users/me/calendarList', params={'minAccessRole': 'writer', 'maxResults': 250})
    except (GoogleError, requests.RequestException) as e:
        return err(str(e), 502)
    cals = [{'id': x['id'], 'name': x.get('summaryOverride') or x.get('summary') or x['id'], 'primary': bool(x.get('primary'))} for x in d.get('items', [])]
    cals.sort(key=lambda x: (not x['primary'], x['name'].lower()))
    return jsonify({'calendars': cals})



# =====================================================================
# Public legal pages (required for Google OAuth publishing / verification)
# =====================================================================

LEGAL_HTML = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{{ title }} — KoldEmail CRM</title>
<style>body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#f6f7f9;color:#1d2230;margin:0;line-height:1.6}.w{max-width:780px;margin:40px auto;background:#fff;border-radius:14px;padding:36px 40px;box-shadow:0 4px 24px #0000000f}h1{margin-top:0}h2{font-size:18px;margin-top:28px}a{color:#2563eb}.m{color:#6b7385;font-size:14px}footer{max-width:780px;margin:0 auto 40px;color:#6b7385;font-size:13px;text-align:center}</style></head>
<body><div class="w"><h1>{{ title }}</h1><p class="m">Last updated: November 28, 2026</p>{{ body|safe }}</div>
<footer>KoldEmail CRM · <a href="/privacy">Privacy Policy</a> · <a href="/terms">Terms of Service</a> · <a href="/login">Sign in</a></footer></body></html>"""

PRIVACY_BODY = """
<p>KoldEmail CRM ("KoldEmail", "we", "us") is a customer relationship management application operated by Koldleads at app.koldemail.com. This policy explains what information we collect, how we use it, and the choices you have.</p>
<h2>Information we collect</h2>
<ul><li><b>Account information</b> — your name and email address, used to sign you in with one-time email codes.</li>
<li><b>Business data you add</b> — contacts, messages, notes, tasks, pipelines, appointments and settings that you or your team enter or import.</li>
<li><b>Connected service credentials</b> — API credentials you choose to save (for example Twilio or an AI provider) and, if you connect Google Calendar, OAuth tokens issued by Google.</li>
<li><b>Technical data</b> — basic server logs (IP address, timestamps, pages requested) used for security and troubleshooting.</li></ul>
<h2>Google user data</h2>
<p>If you connect a Google account, KoldEmail requests access to Google Calendar (<code>calendar.events</code> and <code>calendar.readonly</code>) and your email address. We use this access only to:</p>
<ul><li>read free/busy times on the calendar you choose so those times are not offered on your booking pages;</li>
<li>list your calendars so you can pick which one to sync; and</li>
<li>create, update and delete calendar events for appointments booked, rescheduled or cancelled in KoldEmail.</li></ul>
<p>We do not read the contents of your other events beyond free/busy status, we do not use Google user data for advertising, we do not sell it, and we do not transfer it to third parties except as necessary to provide this feature, to comply with law, or with your consent. KoldEmail's use and transfer of information received from Google APIs adheres to the <a href="https://developers.google.com/terms/api-services-user-data-policy">Google API Services User Data Policy</a>, including the Limited Use requirements. Humans do not read your Google data unless you ask us to for support, it is needed for security, or required by law.</p>
<p>You can disconnect Google at any time in Settings → Integrations, which revokes our token and stops all syncing. You can also remove access at <a href="https://myaccount.google.com/permissions">myaccount.google.com/permissions</a>.</p>
<h2>How we use information</h2>
<p>To provide and secure the service: sending the messages and emails you schedule, running your workflows, syncing your calendar, showing analytics, and supporting you. We do not sell personal information.</p>
<h2>Sharing</h2>
<p>We share data only with service providers needed to run the features you enable (for example your SMS provider, email delivery, Google Calendar, or the AI provider whose key you supply), or when required by law.</p>
<h2>Storage and security</h2>
<p>Data is stored on servers we control. Access is restricted, connections use HTTPS, and credentials are stored server-side and never shown in full in the interface.</p>
<h2>Retention and deletion</h2>
<p>We keep your data while your account is active. You can delete contacts and disconnect integrations at any time. To delete your account and all associated data, email us and we will do so within 30 days.</p>
<h2>Messaging recipients</h2>
<p>Contacts who receive texts can reply STOP to opt out, and email recipients can unsubscribe with one click. Opt-outs are honored automatically.</p>
<h2>Contact</h2>
<p>Questions or deletion requests: <a href="mailto:karstonfox@gmail.com">karstonfox@gmail.com</a>.</p>"""

TERMS_BODY = """
<p>These Terms of Service govern your use of KoldEmail CRM at app.koldemail.com (the "Service"), operated by Koldleads. By using the Service you agree to these terms.</p>
<h2>Your account</h2><p>You are responsible for activity under your account and for keeping access to your email secure. You must provide accurate information and be authorized to act for any business you add.</p>
<h2>Acceptable use</h2><p>You agree to comply with all applicable laws, including the TCPA, CAN-SPAM, carrier messaging rules and data-protection laws. You must have the necessary consent to message your contacts, honor opt-out requests, and not send spam, unlawful, deceptive or harmful content. We may suspend accounts that violate these rules.</p>
<h2>Your data</h2><p>You own the data you put into the Service. You grant us permission to process it only to operate the Service for you, as described in our <a href="/privacy">Privacy Policy</a>.</p>
<h2>Third-party services</h2><p>Features such as SMS, email delivery, Google Calendar and AI replies rely on third-party providers whose terms also apply. You are responsible for charges from providers you connect (for example Twilio).</p>
<h2>Availability</h2><p>We aim to keep the Service available but provide it "as is" without warranties of any kind. We may change or discontinue features.</p>
<h2>Limitation of liability</h2><p>To the maximum extent permitted by law, Koldleads is not liable for indirect, incidental or consequential damages, or for lost profits or data, arising from use of the Service. Our total liability is limited to the amount you paid us in the 12 months before the claim.</p>
<h2>Termination</h2><p>You may stop using the Service at any time. We may suspend or terminate access for violations of these terms.</p>
<h2>Changes</h2><p>We may update these terms; continued use after changes means you accept them.</p>
<h2>Contact</h2><p><a href="mailto:karstonfox@gmail.com">karstonfox@gmail.com</a></p>"""


@app.get('/privacy')
def privacy_page():
    return render_template_string(LEGAL_HTML, title='Privacy Policy', body=PRIVACY_BODY)


@app.get('/terms')
def terms_page():
    return render_template_string(LEGAL_HTML, title='Terms of Service', body=TERMS_BODY)


# --- Startup ---


init_db()
# --- Email replies (IMAP) ---

IMAP_POLL_SECONDS = int(os.environ.get('IMAP_POLL_SECONDS', 90) or 90)
_QUOTE_MARKERS = re.compile(r'^(On .{3,200} wrote:|-{2,}\s*Original Message\s*-{2,}|_{5,}|From: .+|Sent from my \w+.*)$', re.I | re.M)


def _imap_http(cfg):
    """Open a logged-in IMAP connection (patched in tests)."""
    import imaplib
    _public_host_ok(cfg['host'])
    port = int(cfg['port'] or 993)
    if port == 993:
        m = imaplib.IMAP4_SSL(cfg['host'], port, timeout=30)
    else:
        m = imaplib.IMAP4(cfg['host'], port, timeout=30)
        m.starttls()
    m.login(cfg['user'], cfg['password'])
    return m


def account_imap(account):
    if not _acct(account, 'imap_enabled') or not _acct(account, 'imap_host'):
        return None
    return {'host': account['imap_host'], 'port': account['imap_port'] or 993,
            'user': account['imap_user'] or account['smtp_user'] or account['email_from_address'], 'password': account['imap_pass'] or account['smtp_pass']}


def email_text_part(msg):
    """Best plain-text body of a parsed email, with the quoted thread removed."""
    import html as _html
    part = msg.get_body(preferencelist=('plain', 'html')) if hasattr(msg, 'get_body') else None
    if part is None:
        return ''
    try:
        text = part.get_content()
    except Exception:
        text = (part.get_payload(decode=True) or b'').decode('utf-8', 'replace')
    if part.get_content_type() == 'text/html':
        text = re.sub(r'(?is)<(script|style).*?</\1>', '', text)
        text = re.sub(r'(?i)<br\s*/?>|</p>|</div>', '\n', text)
        text = _html.unescape(re.sub(r'<[^>]+>', '', text))
    lines = []
    for ln in text.replace('\r\n', '\n').split('\n'):
        if ln.startswith('>') or _QUOTE_MARKERS.match(ln.strip()):
            break
        lines.append(ln)
    out = '\n'.join(lines).strip()
    return re.sub(r'\n{3,}', '\n\n', out)[:5000] or text.strip()[:5000]


def handle_bounce(c, account_id, msg):
    raw = msg.as_string()
    m = re.search(r'(?im)^(?:Final|Original)-Recipient:\s*[^;]*;\s*<?([^\s>]+@[^\s>]+)>?', raw) or re.search(r'(?i)<([^\s<>]+@[^\s<>]+)>[^\n]*(?:does not exist|not found|unknown|rejected|failed)', raw)
    if not m:
        return False
    addr = m.group(1).strip().lower()
    row = c.execute('SELECT id FROM contacts WHERE account_id=? AND lower(email)=? LIMIT 1', (account_id, addr)).fetchone()
    if not row:
        return False
    c.execute('UPDATE contacts SET email_dnd=1, updated_at=? WHERE id=?', (now_iso(), row['id']))
    log_activity(c, row['id'], account_id, 'email_failed', f'Email bounced ({addr}) — unsubscribed from email')
    return True


def poll_account_inbox(account_id):
    """Fetch new mail since the last check; replies from contacts land in their conversation. Returns a summary dict."""
    import email as _email
    from email import policy as _policy
    from email.utils import parseaddr
    c = db()
    acct = c.execute('SELECT * FROM accounts WHERE id=?', (account_id,)).fetchone()
    c.close()
    cfg = account_imap(acct) if acct else None
    if not cfg:
        return {'ok': False, 'error': 'Reply checking is off'}
    res = {'ok': True, 'imported': 0, 'bounces': 0, 'checked': 0}
    try:
        m = _imap_http(cfg)
    except Exception as e:
        err = smtp_error_text(e)
        _set_imap(account_id, status=f'error: {err}')
        return {'ok': False, 'error': err}
    try:
        typ, _ = m.select('INBOX', readonly=True)
        if typ != 'OK':
            raise RuntimeError('Could not open the INBOX folder')
        uv = (m.untagged_responses.get('UIDVALIDITY') or [b''])[0]
        uv = uv.decode() if isinstance(uv, bytes) else str(uv)
        typ, data = m.uid('search', None, 'ALL')
        uids = [int(x) for x in (data[0] or b'').split()] if typ == 'OK' else []
        last = int(acct['imap_last_uid'] or 0)
        if not last or (acct['imap_uidvalidity'] and uv and uv != acct['imap_uidvalidity']):
            _set_imap(account_id, last_uid=max(uids or [0]) or 1, uidvalidity=uv, status='ok')  # start from now; don't import old mail
            return dict(res, started=True)
        new = sorted(u for u in uids if u > last)[:200]
        own = (acct['email_from_address'] or '').lower()
        for uid in new:
            typ, msgdata = m.uid('fetch', str(uid), '(BODY.PEEK[])')
            raw = next((p[1] for p in (msgdata or []) if isinstance(p, tuple)), None)
            last = max(last, uid)
            if not raw:
                continue
            res['checked'] += 1
            msg = _email.message_from_bytes(raw, policy=_policy.default)
            sender = parseaddr(str(msg.get('From', '')))[1].lower()
            local = sender.split('@')[0]
            fire = None
            c = db()
            try:
                if local in ('mailer-daemon', 'postmaster') or msg.get_content_type() == 'multipart/report':
                    if handle_bounce(c, account_id, msg):
                        res['bounces'] += 1
                        c.commit()
                    continue
                if not sender or sender == own:
                    continue
                contact = c.execute('SELECT * FROM contacts WHERE account_id=? AND lower(email)=? ORDER BY id LIMIT 1', (account_id, sender)).fetchone()
                if not contact:
                    continue  # only track conversations with existing contacts
                msgid = str(msg.get('Message-ID', '')).strip()
                if msgid and c.execute('SELECT 1 FROM messages WHERE provider_id=? LIMIT 1', (msgid,)).fetchone():
                    continue
                subject = str(msg.get('Subject', '') or '')[:300]
                body = email_text_part(msg) or '(no text)'
                conv = get_or_create_conversation(c, account_id, contact['id'])
                now = now_iso()
                c.execute("INSERT INTO messages(conversation_id, direction, body, sent_at, status, channel, subject, provider_id) VALUES (?, 'inbound', ?, ?, 'received', 'email', ?, ?)",
                          (conv['id'], body, now, subject, msgid))
                c.execute('UPDATE conversations SET last_message=?, last_direction=?, last_at=?, unread=unread+1 WHERE id=?', (f'✉ {subject or body[:60]}', 'inbound', now, conv['id']))
                c.execute('UPDATE contacts SET last_activity_at=? WHERE id=?', (now, contact['id']))
                log_activity(c, contact['id'], account_id, 'email_in', f'{subject}: {body[:200]}')
                c.commit()
                res['imported'] += 1
                fire = (contact['id'], body)
            finally:
                c.close()
            if fire:
                stop_on_reply(account_id, fire[0])
                trigger_workflows('customer_replied', fire[0], account_id, {'body': fire[1], 'channel': 'email'})
        _set_imap(account_id, last_uid=last, uidvalidity=uv, status='ok')
    except Exception as e:
        _set_imap(account_id, status=f'error: {str(e)[:200]}')
        res = {'ok': False, 'error': str(e)[:300]}
    finally:
        try:
            m.logout()
        except Exception:
            pass
    return res


def _set_imap(account_id, last_uid=None, uidvalidity=None, status=None):
    c = db()
    sets, vals = [], []
    if last_uid is not None:
        sets.append('imap_last_uid=?'); vals.append(int(last_uid))
    if uidvalidity is not None:
        sets.append('imap_uidvalidity=?'); vals.append(uidvalidity)
    if status is not None:
        sets.append('imap_status=?'); vals.append(f'{status} · {now_iso()}')
    if sets:
        c.execute(f"UPDATE accounts SET {', '.join(sets)} WHERE id=?", vals + [account_id])
        c.commit()
    c.close()


# =====================================================================
# Sites & Funnels (website builder), Reputation, Missed-call text back,
# Web chat widget, Uploads, Platform AI
# =====================================================================

UPLOAD_DIR = os.environ.get('UPLOAD_DIR') or os.path.join(DATA_DIR, 'uploads')
os.makedirs(UPLOAD_DIR, exist_ok=True)
IMAGE_TYPES = {b'\x89PNG': ('png', 'image/png'), b'\xff\xd8\xff': ('jpg', 'image/jpeg'), b'GIF8': ('gif', 'image/gif'), b'RIFF': ('webp', 'image/webp')}
_public_hits = {}


def public_rate_ok(bucket, limit=8, window=600):
    """Simple in-memory per-IP limiter for public endpoints (single process)."""
    ip = (request.headers.get('X-Forwarded-For', '') or request.remote_addr or '').split(',')[0].strip()
    key = (bucket, ip)
    now = time.time()
    hits = [t for t in _public_hits.get(key, []) if now - t < window]
    if len(hits) >= limit:
        _public_hits[key] = hits
        return False
    hits.append(now)
    _public_hits[key] = hits
    if len(_public_hits) > 5000:
        _public_hits.clear()
    return True


@app.post('/api/uploads')
@require_auth
def upload_file():
    f = request.files.get('file')
    if not f:
        return err('Choose an image')
    data = f.read(5 * 1024 * 1024 + 1)
    if len(data) > 5 * 1024 * 1024:
        return err('Images must be under 5 MB')
    kind = next((v for k, v in IMAGE_TYPES.items() if data.startswith(k)), None)
    if not kind or (kind[0] == 'webp' and data[8:12] != b'WEBP'):
        return err('Upload a PNG, JPG, GIF or WebP image')
    fid = f"{secrets.token_hex(10)}.{kind[0]}"
    with open(os.path.join(UPLOAD_DIR, fid), 'wb') as fh:
        fh.write(data)
    c = db()
    c.execute('INSERT INTO uploads(id, account_id, filename, mime, size, created_at) VALUES (?, ?, ?, ?, ?, ?)',
              (fid, g.account['id'], (f.filename or '')[:200], kind[1], len(data), now_iso()))
    c.commit()
    c.close()
    return jsonify({'url': f"{BASE_URL or request.host_url.rstrip('/')}/media/{fid}"}), 201


@app.get('/media/<fid>')
def serve_media(fid):
    if not re.fullmatch(r'[0-9a-f]{20}\.(png|jpg|gif|webp)', fid):
        return ('Not found', 404)
    path = os.path.join(UPLOAD_DIR, fid)
    if not os.path.exists(path):
        return ('Not found', 404)
    mime = {'png': 'image/png', 'jpg': 'image/jpeg', 'gif': 'image/gif', 'webp': 'image/webp'}[fid.rsplit('.', 1)[1]]
    with open(path, 'rb') as fh:
        resp = Response(fh.read(), mimetype=mime)
    resp.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    return resp


# --- AI (sub-account key, or the agency's platform key) ---

AI_PLATFORM_DAILY_LIMIT = int(os.environ.get('AI_PLATFORM_DAILY_LIMIT', '25'))


def get_config(c, key, default=''):
    r = c.execute('SELECT value FROM app_config WHERE key=?', (key,)).fetchone()
    return r['value'] if r and r['value'] is not None else default


def set_config(c, key, value):
    c.execute('INSERT INTO app_config(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key, value))


def _ai_http(provider, api_key, model, system, user, max_tokens, json_mode):
    if provider == 'anthropic':
        r = requests.post('https://api.anthropic.com/v1/messages', headers={'x-api-key': api_key, 'anthropic-version': '2023-06-01'},
                          json={'model': model, 'max_tokens': max_tokens, 'system': system, 'messages': [{'role': 'user', 'content': user}]}, timeout=180)
        if r.ok:
            return ''.join(b.get('text', '') for b in r.json().get('content', [])), ''
        return None, _resp_error(r)
    body = {'model': model, 'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}], 'max_tokens': max_tokens}
    if json_mode:
        body['response_format'] = {'type': 'json_object'}
    r = requests.post('https://api.openai.com/v1/chat/completions', headers={'Authorization': f'Bearer {api_key}'}, json=body, timeout=180)
    if r.ok:
        return r.json()['choices'][0]['message']['content'], ''
    return None, _resp_error(r)


def ai_complete(account, system, user, kind='general', max_tokens=6000, json_mode=False):
    """Run one AI completion. Uses the sub-account's own AI key when set, otherwise the agency platform key
    (capped per sub-account per day). Returns (text, error)."""
    c = db()
    platform = 0
    if account['ai_key']:
        provider, key, model = account['ai_provider'] or 'openai', account['ai_key'], account['ai_model'] or ''
    else:
        provider, key = get_config(c, 'platform_ai_provider', 'anthropic'), get_config(c, 'platform_ai_key')
        model, platform = get_config(c, 'platform_ai_model'), 1
        if not key:
            c.close()
            return None, 'No AI key is set up. Add one in Settings → AI, or ask your agency admin to add a platform AI key.'
        used = c.execute('SELECT COUNT(*) FROM ai_usage WHERE account_id=? AND platform_key=1 AND created_at>=?',
                         (account['id'], to_iso(now_dt() - timedelta(days=1)))).fetchone()[0]
        if used >= AI_PLATFORM_DAILY_LIMIT:
            c.close()
            return None, f'Daily AI limit reached ({AI_PLATFORM_DAILY_LIMIT}/day). Try again tomorrow or add your own AI key in Settings → AI.'
    model = model or ('claude-haiku-4-5' if provider == 'anthropic' else 'gpt-4o-mini')
    c.execute('INSERT INTO ai_usage(account_id, kind, platform_key, created_at) VALUES (?, ?, ?, ?)', (account['id'], kind, platform, now_iso()))
    c.commit()
    c.close()
    try:
        return _ai_http(provider, key, model, system, user, max_tokens, json_mode)
    except Exception as e:
        return None, f'AI request failed: {e}'


def extract_json(text):
    if not text:
        return None
    t = text.strip()
    m = re.search(r'```(?:json)?\s*(.*?)```', t, re.S)
    if m:
        t = m.group(1)
    i, j = t.find('{'), t.rfind('}')
    if i < 0 or j < 0:
        return None
    try:
        return json.loads(t[i:j + 1])
    except Exception:
        return None


@app.get('/api/admin/ai')
@require_auth
def get_platform_ai():
    if not is_agency_admin():
        return err('Agency admins only', 403)
    c = db()
    out = {'provider': get_config(c, 'platform_ai_provider', 'anthropic'), 'model': get_config(c, 'platform_ai_model'),
           'key_set': bool(get_config(c, 'platform_ai_key')), 'daily_limit': AI_PLATFORM_DAILY_LIMIT,
           'used_30d': c.execute('SELECT COUNT(*) FROM ai_usage WHERE platform_key=1 AND created_at>=?', (to_iso(now_dt() - timedelta(days=30)),)).fetchone()[0]}
    c.close()
    return jsonify(out)


@app.patch('/api/admin/ai')
@require_auth
def set_platform_ai():
    if not is_agency_admin():
        return err('Agency admins only', 403)
    d = req_json()
    c = db()
    if 'provider' in d:
        if d['provider'] not in ('openai', 'anthropic'):
            c.close()
            return err('Provider must be openai or anthropic')
        set_config(c, 'platform_ai_provider', d['provider'])
    if 'model' in d:
        set_config(c, 'platform_ai_model', str(d['model'] or '').strip()[:80])
    if d.get('key'):
        set_config(c, 'platform_ai_key', str(d['key']).strip())
    if d.get('clear_key'):
        set_config(c, 'platform_ai_key', '')
    c.commit()
    c.close()
    return jsonify({'ok': True})


# --- Site blocks ---

def _f(key, type_, label, **kw):
    return dict(key=key, type=type_, label=label, **kw)


BLOCK_TYPES = {
    'hero': {'label': 'Hero banner', 'icon': '🏁', 'fields': [
        _f('eyebrow', 'text', 'Small label above the headline'), _f('headline', 'text', 'Headline'), _f('subheadline', 'textarea', 'Subheadline'),
        _f('button_text', 'text', 'Button text'), _f('button_link', 'link', 'Button link'),
        _f('button2_text', 'text', 'Second button text'), _f('button2_link', 'link', 'Second button link'),
        _f('image', 'image', 'Background / side image'), _f('style', 'select', 'Layout', options=['gradient', 'image', 'split', 'light'])]},
    'features': {'label': 'Services / features', 'icon': '✨', 'fields': [
        _f('title', 'text', 'Title'), _f('subtitle', 'textarea', 'Subtitle'),
        _f('items', 'items', 'Items', item_fields=[_f('icon', 'text', 'Emoji icon'), _f('title', 'text', 'Title'), _f('text', 'textarea', 'Text')])]},
    'text': {'label': 'Text section', 'icon': '📝', 'fields': [_f('title', 'text', 'Title'), _f('body', 'textarea', 'Text'), _f('image', 'image', 'Image (optional)')]},
    'stats': {'label': 'Numbers / stats', 'icon': '📊', 'fields': [_f('items', 'items', 'Stats', item_fields=[_f('value', 'text', 'Number'), _f('label', 'text', 'Label')])]},
    'testimonials': {'label': 'Testimonials', 'icon': '⭐', 'fields': [
        _f('title', 'text', 'Title'), _f('items', 'items', 'Reviews', item_fields=[_f('quote', 'textarea', 'Quote'), _f('name', 'text', 'Name'), _f('detail', 'text', 'Detail (e.g. city)')])]},
    'gallery': {'label': 'Photo gallery', 'icon': '🖼', 'fields': [_f('title', 'text', 'Title'), _f('items', 'items', 'Photos', item_fields=[_f('image', 'image', 'Photo'), _f('caption', 'text', 'Caption')])]},
    'pricing': {'label': 'Pricing', 'icon': '💲', 'fields': [
        _f('title', 'text', 'Title'), _f('subtitle', 'textarea', 'Subtitle'),
        _f('items', 'items', 'Plans', item_fields=[_f('name', 'text', 'Plan name'), _f('price', 'text', 'Price'), _f('period', 'text', 'Per (e.g. /mo)'),
                                                      _f('features', 'textarea', 'Features (one per line)'), _f('button_text', 'text', 'Button text'),
                                                      _f('button_link', 'link', 'Button link'), _f('featured', 'checkbox', 'Highlight this plan')])]},
    'faq': {'label': 'FAQ', 'icon': '❓', 'fields': [_f('title', 'text', 'Title'), _f('items', 'items', 'Questions', item_fields=[_f('q', 'text', 'Question'), _f('a', 'textarea', 'Answer')])]},
    'cta': {'label': 'Call to action', 'icon': '📣', 'fields': [_f('headline', 'text', 'Headline'), _f('text', 'textarea', 'Text'), _f('button_text', 'text', 'Button text'), _f('button_link', 'link', 'Button link')]},
    'form': {'label': 'Lead form', 'icon': '📋', 'fields': [
        _f('title', 'text', 'Title'), _f('text', 'textarea', 'Text'), _f('form_key', 'form', 'Save leads to form'),
        _f('show_email', 'checkbox', 'Ask for email'), _f('show_message', 'checkbox', 'Ask for a message'),
        _f('button_text', 'text', 'Button text'), _f('success', 'text', 'Thank-you message'), _f('redirect', 'link', 'Or send them to page/URL after submit'), _f('tags', 'text', 'Tag new leads with')]},
    'calendar': {'label': 'Booking calendar', 'icon': '📅', 'fields': [_f('title', 'text', 'Title'), _f('text', 'textarea', 'Text'), _f('calendar', 'calendar', 'Calendar')]},
    'video': {'label': 'Video', 'icon': '▶', 'fields': [_f('title', 'text', 'Title'), _f('url', 'link', 'YouTube or Vimeo link'), _f('text', 'textarea', 'Text below')]},
    'contact': {'label': 'Contact info + map', 'icon': '📍', 'fields': [
        _f('title', 'text', 'Title'), _f('phone', 'text', 'Phone'), _f('email', 'text', 'Email'), _f('address', 'text', 'Address'),
        _f('hours', 'textarea', 'Hours'), _f('show_map', 'checkbox', 'Show Google map')]},
    'logos': {'label': 'Trust badges', 'icon': '🛡', 'fields': [_f('title', 'text', 'Title'), _f('items', 'items', 'Badges', item_fields=[_f('text', 'text', 'Badge text')])]},
}
SITE_FONTS = {'Inter': ('Inter', 'Inter'), 'Poppins': ('Poppins', 'Poppins'), 'Montserrat': ('Montserrat', 'Inter'), 'Playfair': ('Playfair Display', 'Inter'),
              'Lora': ('Lora', 'Lora'), 'Oswald': ('Oswald', 'Roboto'), 'DM Sans': ('DM Sans', 'DM Sans'), 'Merriweather': ('Merriweather', 'Open Sans')}


def clean_blocks(blocks):
    out = []
    for b in (blocks if isinstance(blocks, list) else [])[:40]:
        if not isinstance(b, dict) or b.get('type') not in BLOCK_TYPES:
            continue
        nb = {'type': b['type'], 'id': str(b.get('id') or secrets.token_hex(4))[:12]}
        for f in BLOCK_TYPES[b['type']]['fields']:
            v = b.get(f['key'])
            if f['type'] == 'items':
                items = []
                for it in (v if isinstance(v, list) else [])[:24]:
                    if isinstance(it, dict):
                        items.append({sf['key']: (bool(it.get(sf['key'])) if sf['type'] == 'checkbox' else str(it.get(sf['key']) or '')[:3000]) for sf in f['item_fields']})
                nb['items'] = items
            elif f['type'] == 'checkbox':
                nb[f['key']] = bool(v)
            elif v is not None:
                nb[f['key']] = str(v)[:5000]
        out.append(nb)
    return out


def clean_theme(t):
    t = t if isinstance(t, dict) else {}
    color = str(t.get('color') or '#2563eb')
    return {'color': color if re.fullmatch(r'#[0-9a-fA-F]{6}', color) else '#2563eb',
            'font': t.get('font') if t.get('font') in SITE_FONTS else 'Inter',
            'logo': str(t.get('logo') or '')[:500], 'dark': bool(t.get('dark'))}


def _e(s):
    return _html.escape(str(s or ''), quote=True)


def _nl(s):
    return _e(s).replace('\n', '<br>')


def site_link(v, base):
    v = str(v or '').strip()
    if not v:
        return ''
    if re.match(r'^(https?://|tel:|mailto:|sms:|#)', v, re.I):
        return v
    if v.startswith('/') and not v.startswith('//'):
        return base + v
    if re.fullmatch(r'\+?[\d\s().-]{7,}', v):
        return 'tel:' + re.sub(r'[^\d+]', '', v)
    if re.fullmatch(r'[\w.+-]+@[\w-]+\.[\w.]+', v):
        return 'mailto:' + v
    if re.match(r'^[\w-]+(\.[\w-]+)+(/.*)?$', v):
        return 'https://' + v
    return ''


def site_img(v):
    v = str(v or '').strip()
    return v if re.match(r'^https?://', v, re.I) else ''


def _p(b, key, tag='p', cls=''):
    """Optional paragraph/heading for a block field."""
    if not b.get(key):
        return ''
    c = f' class="{cls}"' if cls else ''
    return f'<{tag}{c}>{_nl(b.get(key))}</{tag}>'


def _btn(text, link, base, cls='btn'):
    href = site_link(link, base)
    return f'<a class="{cls}" href="{_e(href or "#")}">{_e(text)}</a>' if text else ''


def video_embed(url):
    u = str(url or '')
    m = re.search(r'(?:youtube\.com/(?:watch\?v=|embed/|shorts/)|youtu\.be/)([\w-]{11})', u)
    if m:
        return f'https://www.youtube-nocookie.com/embed/{m.group(1)}'
    m = re.search(r'vimeo\.com/(?:video/)?(\d+)', u)
    if m:
        return f'https://player.vimeo.com/video/{m.group(1)}'
    return ''


def render_block(b, ctx):
    t, base = b['type'], ctx['base']
    sec = f'<section class="blk blk-{t}" id="{_e(b.get("id"))}">'
    h2 = lambda k='title': f'<h2>{_e(b.get(k))}</h2>' if b.get(k) else ''
    sub = lambda k='subtitle': f'<p class="lead">{_nl(b.get(k))}</p>' if b.get(k) else ''
    items = b.get('items') or []
    if t == 'hero':
        style = b.get('style') or 'gradient'
        img = site_img(b.get('image'))
        btns = _btn(b.get('button_text'), b.get('button_link'), base) + _btn(b.get('button2_text'), b.get('button2_link'), base, 'btn btn-ghost')
        inner = (f'<div class="eyebrow">{_e(b.get("eyebrow"))}</div>' if b.get('eyebrow') else '') + f'<h1>{_e(b.get("headline"))}</h1>' + \
                (f'<p class="lead">{_nl(b.get("subheadline"))}</p>' if b.get('subheadline') else '') + (f'<div class="btns">{btns}</div>' if btns else '')
        if style == 'split' and img:
            return f'<section class="blk hero hero-split" id="{_e(b.get("id"))}"><div class="wrap split"><div>{inner}</div><img src="{_e(img)}" alt=""></div></section>'
        bg = f' style="background-image:linear-gradient(rgba(10,12,20,.62),rgba(10,12,20,.62)),url(\'{_e(img)}\')"' if style == 'image' and img else ''
        return f'<section class="blk hero hero-{_e(style)}" id="{_e(b.get("id"))}"{bg}><div class="wrap narrow center">{inner}</div></section>'
    if t == 'features':
        cards = ''.join(f'<div class="card">{_p(i, "icon", "div", "icon")}<h3>{_e(i.get("title"))}</h3><p>{_nl(i.get("text"))}</p></div>' for i in items)
        return f'{sec}<div class="wrap center">{h2()}{sub()}</div><div class="wrap grid">{cards}</div></section>'
    if t == 'text':
        img = site_img(b.get('image'))
        if img:
            return f'{sec}<div class="wrap split"><div>{h2()}<p>{_nl(b.get("body"))}</p></div><img src="{_e(img)}" alt=""></div></section>'
        return f'{sec}<div class="wrap narrow">{h2()}<p>{_nl(b.get("body"))}</p></div></section>'
    if t == 'stats':
        return f'{sec}<div class="wrap stats">' + ''.join(f'<div><b>{_e(i.get("value"))}</b><span>{_e(i.get("label"))}</span></div>' for i in items) + '</div></section>'
    if t == 'testimonials':
        cards = ''.join(f'<figure class="card quote"><div class="stars">★★★★★</div><blockquote>“{_nl(i.get("quote"))}”</blockquote><figcaption><b>{_e(i.get("name"))}</b>{" · " + _e(i.get("detail")) if i.get("detail") else ""}</figcaption></figure>' for i in items)
        return f'{sec}<div class="wrap center">{h2()}</div><div class="wrap grid">{cards}</div></section>'
    if t == 'gallery':
        pics = ''.join(f'<figure><img src="{_e(site_img(i.get("image")))}" alt="{_e(i.get("caption"))}" loading="lazy">{_p(i, "caption", "figcaption")}</figure>' for i in items if site_img(i.get('image')))
        return f'{sec}<div class="wrap center">{h2()}</div><div class="wrap gallery">{pics}</div></section>'
    if t == 'pricing':
        cards = ''
        for i in items:
            feats = ''.join(f'<li>{_e(x)}</li>' for x in str(i.get('features') or '').split('\n') if x.strip())
            cards += (f'<div class="card plan{" featured" if i.get("featured") else ""}"><h3>{_e(i.get("name"))}</h3><div class="price">{_e(i.get("price"))}<small>{_e(i.get("period"))}</small></div>'
                      f'<ul>{feats}</ul>{_btn(i.get("button_text"), i.get("button_link"), base)}</div>')
        return f'{sec}<div class="wrap center">{h2()}{sub()}</div><div class="wrap grid">{cards}</div></section>'
    if t == 'faq':
        qs = ''.join(f'<details><summary>{_e(i.get("q"))}</summary><p>{_nl(i.get("a"))}</p></details>' for i in items)
        return f'{sec}<div class="wrap narrow">{h2()}{qs}</div></section>'
    if t == 'cta':
        return f'{sec}<div class="wrap narrow center"><h2>{_e(b.get("headline"))}</h2>{_p(b, "text", "p", "lead")}<div class="btns">{_btn(b.get("button_text"), b.get("button_link"), base, "btn btn-light")}</div></div></section>'
    if t == 'form':
        key = b.get('form_key') or ctx.get('default_form') or ''
        redirect_to = site_link(b.get('redirect'), base)
        fields = ('<div class="row2"><input name="first_name" placeholder="First name" required autocomplete="given-name"><input name="last_name" placeholder="Last name" autocomplete="family-name"></div>'
                  '<input name="phone" type="tel" placeholder="Phone number" required autocomplete="tel">' +
                  ('<input name="email" type="email" placeholder="Email" autocomplete="email">' if b.get('show_email', True) else '') +
                  ('<textarea name="message" rows="3" placeholder="How can we help?"></textarea>' if b.get('show_message') else ''))
        consent = f'<p class="fine">By submitting, you agree to receive texts from {_e(ctx["business"])}. Msg &amp; data rates may apply. Reply STOP to opt out.</p>'
        return (f'{sec}<div class="wrap narrow center">{h2()}{_p(b, "text", "p", "lead")}</div>'
                f'<div class="wrap formwrap"><form class="card leadform" data-key="{_e(key)}" data-tags="{_e(b.get("tags") or "website")}" data-redirect="{_e(redirect_to)}" data-success="{_e(b.get("success") or "Thanks! We got your info and will be in touch shortly.")}">'
                f'{fields}<button class="btn" type="submit">{_e(b.get("button_text") or "Submit")}</button>{consent}<div class="formmsg"></div></form></div></section>')
    if t == 'calendar':
        slug = b.get('calendar') or ctx.get('default_calendar') or ''
        frame = f'<iframe class="bookframe" src="{_e(ctx["root"])}/book/{_e(slug)}" loading="lazy" title="Book an appointment"></iframe>' if slug else '<p class="muted center">Choose a calendar for this section.</p>'
        return f'{sec}<div class="wrap narrow center">{h2()}{_p(b, "text", "p", "lead")}</div><div class="wrap">{frame}</div></section>'
    if t == 'video':
        src = video_embed(b.get('url'))
        v = f'<div class="video"><iframe src="{_e(src)}" allow="autoplay; encrypted-media; picture-in-picture" allowfullscreen loading="lazy" title="Video"></iframe></div>' if src else ''
        return f'{sec}<div class="wrap narrow center">{h2()}{v}{_p(b, "text")}</div></section>'
    if t == 'contact':
        rows = ''
        if b.get('phone'):
            rows += f'<p>📞 <a href="{_e(site_link(b["phone"], base))}">{_e(b["phone"])}</a></p>'
        if b.get('email'):
            rows += f'<p>✉ <a href="mailto:{_e(b["email"])}">{_e(b["email"])}</a></p>'
        if b.get('address'):
            rows += f'<p>📍 {_e(b["address"])}</p>'
        if b.get('hours'):
            rows += f'<p>🕑 {_nl(b["hours"])}</p>'
        m = f'<iframe class="map" src="https://maps.google.com/maps?q={_e(requests.utils.quote(b["address"]))}&amp;output=embed" loading="lazy" title="Map"></iframe>' if b.get('show_map') and b.get('address') else ''
        return f'{sec}<div class="wrap split"><div>{h2()}{rows}</div>{m}</div></section>'
    if t == 'logos':
        return f'{sec}<div class="wrap center">{_p(b, "title", "div", "eyebrow")}<div class="badges">' + ''.join(f'<span>✔ {_e(i.get("text"))}</span>' for i in items) + '</div></div></section>'
    return ''


SITE_CSS = """*{box-sizing:border-box}html{scroll-behavior:smooth}body{margin:0;font-family:var(--bf),system-ui,sans-serif;color:var(--tx);background:var(--bg);line-height:1.6;-webkit-font-smoothing:antialiased}
h1,h2,h3{font-family:var(--hf),system-ui,sans-serif;line-height:1.15;margin:0 0 .5em;letter-spacing:-.01em}h1{font-size:clamp(2.1rem,5vw,3.6rem);font-weight:800}h2{font-size:clamp(1.6rem,3.4vw,2.4rem);font-weight:800}h3{font-size:1.15rem}
a{color:var(--c)}img{max-width:100%;display:block}.wrap{max-width:1140px;margin:0 auto;padding:0 22px}.narrow{max-width:760px}.center{text-align:center}.lead{font-size:1.15rem;color:var(--mut);margin:0 auto 1.2em;max-width:680px}.muted{color:var(--mut)}
.nav{position:sticky;top:0;z-index:20;background:color-mix(in srgb,var(--bg) 88%,transparent);backdrop-filter:blur(10px);border-bottom:1px solid var(--bd)}.nav .wrap{display:flex;align-items:center;gap:22px;height:66px}.brand{font-family:var(--hf);font-weight:800;font-size:1.2rem;color:var(--tx);text-decoration:none;display:flex;align-items:center;gap:10px}.brand img{height:38px;width:auto}
.nav .links{display:flex;gap:18px;margin-left:auto;align-items:center}.nav .links a{color:var(--tx);text-decoration:none;font-weight:500;font-size:.95rem;opacity:.85}.nav .links a:hover{opacity:1}.nav .links a.btn{color:#fff;opacity:1}.menu-t{display:none;margin-left:auto;background:none;border:0;font-size:1.6rem;color:var(--tx)}
.btn{display:inline-block;background:var(--c);color:#fff!important;padding:.85em 1.6em;border-radius:10px;font-weight:700;text-decoration:none;border:0;cursor:pointer;font-size:1rem;box-shadow:0 6px 18px color-mix(in srgb,var(--c) 35%,transparent);transition:transform .15s}.btn:hover{transform:translateY(-1px)}.btn-ghost{background:transparent;border:2px solid currentColor;color:inherit!important;box-shadow:none}.btn-light{background:#fff;color:var(--c)!important}.btns{display:flex;gap:12px;justify-content:center;flex-wrap:wrap;margin-top:1.4em}
.blk{padding:78px 0;scroll-margin-top:66px}.blk:nth-of-type(even):not(.hero):not(.blk-cta){background:var(--alt)}.eyebrow{text-transform:uppercase;letter-spacing:.12em;font-size:.8rem;font-weight:700;color:var(--c);margin-bottom:.8em}
.hero{padding:120px 0 110px;color:#fff;background:linear-gradient(135deg,var(--c),color-mix(in srgb,var(--c) 55%,#0b1020));background-size:cover;background-position:center}.hero .lead{color:rgba(255,255,255,.88)}.hero .eyebrow{color:rgba(255,255,255,.85)}.hero .btn{background:#fff;color:var(--c)!important}.hero .btn-ghost{background:transparent;color:#fff!important}
.hero-light{background:var(--alt);color:var(--tx)}.hero-light .lead{color:var(--mut)}.hero-light .eyebrow{color:var(--c)}.hero-light .btn{background:var(--c);color:#fff!important}.hero-light .btn-ghost{color:var(--c)!important;background:transparent}
.hero-split{background:var(--alt);color:var(--tx);text-align:left}.hero-split .lead{color:var(--mut);margin-left:0}.hero-split .btns{justify-content:flex-start}.hero-split .btn{background:var(--c);color:#fff!important}.hero-split .btn-ghost{color:var(--c)!important;background:transparent}.hero-split .eyebrow{color:var(--c)}
.split{display:grid;grid-template-columns:1.1fr 1fr;gap:48px;align-items:center}.split img,.split .map{border-radius:16px;width:100%;box-shadow:0 20px 50px rgba(0,0,0,.12)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:22px;margin-top:34px}.card{background:var(--card);border:1px solid var(--bd);border-radius:16px;padding:28px;box-shadow:0 4px 20px rgba(0,0,0,.04);text-align:left}.card .icon{font-size:2rem;margin-bottom:.4em}.card p{color:var(--mut);margin:0}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:20px;text-align:center}.stats b{display:block;font-size:2.6rem;font-family:var(--hf);color:var(--c);line-height:1.1}.stats span{color:var(--mut)}
.quote blockquote{margin:.4em 0 1em;font-size:1.05rem}.stars{color:#f5b301;letter-spacing:2px}.quote figcaption{color:var(--mut);font-size:.92rem}
.gallery{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:14px;margin-top:30px}.gallery figure{margin:0}.gallery img{border-radius:12px;aspect-ratio:4/3;object-fit:cover;width:100%}.gallery figcaption{color:var(--mut);font-size:.9rem;margin-top:6px}
.plan{text-align:center}.plan.featured{border:2px solid var(--c);transform:scale(1.03)}.price{font-size:2.4rem;font-weight:800;font-family:var(--hf);margin:.2em 0}.price small{font-size:1rem;color:var(--mut);font-weight:500}.plan ul{list-style:none;padding:0;margin:1em 0 1.5em;text-align:left}.plan li{padding:6px 0 6px 26px;position:relative;color:var(--mut)}.plan li:before{content:'✓';position:absolute;left:0;color:var(--c);font-weight:800}
details{border-bottom:1px solid var(--bd);padding:16px 0}summary{cursor:pointer;font-weight:600;font-size:1.05rem}details p{color:var(--mut);margin:.6em 0 0}
.blk-cta{background:linear-gradient(135deg,var(--c),color-mix(in srgb,var(--c) 60%,#000));color:#fff}.blk-cta .lead{color:rgba(255,255,255,.9)}
.formwrap{max-width:560px}.leadform{display:grid;gap:12px}.leadform input,.leadform textarea{width:100%;padding:13px 14px;border:1px solid var(--bd);border-radius:10px;font:inherit;background:var(--bg);color:var(--tx)}.leadform input:focus,.leadform textarea:focus{outline:2px solid var(--c);border-color:transparent}.row2{display:grid;grid-template-columns:1fr 1fr;gap:12px}.fine{font-size:.75rem;color:var(--mut);margin:0}.formmsg{font-weight:600}.formmsg.ok{color:#16a34a}.formmsg.err{color:#dc2626}
.bookframe{width:100%;height:760px;border:1px solid var(--bd);border-radius:16px;background:#fff}.video{position:relative;padding-top:56.25%;border-radius:16px;overflow:hidden;margin:20px 0}.video iframe{position:absolute;inset:0;width:100%;height:100%;border:0}.map{height:340px;border:0}
.badges{display:flex;flex-wrap:wrap;gap:12px 28px;justify-content:center;font-weight:600;color:var(--mut)}.blk-logos{padding:36px 0}
footer{background:#0b1020;color:#cbd2e1;padding:46px 0;font-size:.92rem}footer .wrap{display:flex;flex-wrap:wrap;gap:20px;justify-content:space-between}footer a{color:#fff}
.callbar{display:none}
@media(max-width:820px){.split{grid-template-columns:1fr}.nav .links{display:none;position:absolute;top:66px;left:0;right:0;flex-direction:column;background:var(--bg);padding:16px;border-bottom:1px solid var(--bd)}.nav .links.open{display:flex}.menu-t{display:block}.blk{padding:56px 0}.hero{padding:84px 0}.row2{grid-template-columns:1fr}
.callbar{display:flex;position:fixed;bottom:0;left:0;right:0;z-index:30}.callbar a{flex:1;text-align:center;padding:14px;font-weight:700;color:#fff;text-decoration:none;background:var(--c)}.callbar a+a{background:#111827}body.has-callbar{padding-bottom:50px}}"""

SITE_JS = """document.querySelectorAll('.menu-t').forEach(b=>b.onclick=()=>document.querySelector('.nav .links').classList.toggle('open'));
document.querySelectorAll('form.leadform').forEach(f=>f.addEventListener('submit',async e=>{e.preventDefault();const m=f.querySelector('.formmsg'),b=f.querySelector('button');if(!f.dataset.key){m.className='formmsg err';m.textContent='This form is not connected yet.';return}
const d=Object.fromEntries(new FormData(f).entries());d.tags=f.dataset.tags;d.source='website';b.disabled=true;
try{const r=await fetch(ROOT+'/api/forms/'+f.dataset.key+'/submit',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(d)});const j=await r.json();if(!r.ok)throw new Error(j.error||'Something went wrong');
if(f.dataset.redirect){location.href=f.dataset.redirect;return}f.reset();m.className='formmsg ok';m.textContent=f.dataset.success}catch(x){m.className='formmsg err';m.textContent=x.message}b.disabled=false}));"""


def render_site_page(c, site, page, pages, preview=False, blocks=None, theme=None):
    acct = c.execute('SELECT * FROM accounts WHERE id=?', (site['account_id'],)).fetchone()
    theme = clean_theme(theme if theme is not None else json.loads(site['theme'] or '{}'))
    settings = json.loads(site['settings'] or '{}')
    root = BASE_URL or request.host_url.rstrip('/')
    base = f"{root}/s/{site['slug']}"
    blocks = clean_blocks(blocks if blocks is not None else json.loads(page['blocks'] or '[]'))
    cal = c.execute('SELECT slug FROM calendars WHERE account_id=? AND active=1 ORDER BY id LIMIT 1', (site['account_id'],)).fetchone()
    ctx = {'base': base, 'root': root, 'business': settings.get('brand') or acct['name'], 'default_form': settings.get('form_key', ''), 'default_calendar': cal['slug'] if cal else ''}
    hf, bf = SITE_FONTS[theme['font']]
    dark = theme['dark']
    pal = ('--bg:#0d1117;--alt:#131a24;--card:#161e2b;--tx:#e8edf5;--mut:#9aa6b8;--bd:#253041' if dark else
           '--bg:#ffffff;--alt:#f5f7fb;--card:#ffffff;--tx:#0f172a;--mut:#5b6476;--bd:#e5e8ef')
    nav_pages = [p for p in pages if p['path'] != '__thanks' and not p['path'].startswith('_')]
    links = ''.join(f'<a href="{_e(base + ("/" + p["path"] if p["path"] else ""))}">{_e(p["title"])}</a>' for p in nav_pages) if len(nav_pages) > 1 else ''
    phone = settings.get('phone') or ''
    cta = f'<a class="btn" href="{_e(site_link(phone, base))}">Call {_e(phone)}</a>' if phone else ''
    logo = site_img(theme.get('logo'))
    brand_name = settings.get('brand') or site['name']
    brand_inner = f'<img src="{_e(logo)}" alt="{_e(brand_name)}">' if logo else _e(brand_name)
    brand = f'<a class="brand" href="{_e(base)}">{brand_inner}</a>'
    body = ''.join(render_block(b, ctx) for b in blocks) or '<section class="blk"><div class="wrap center muted">This page is empty — add a section.</div></section>'
    year = now_dt().year
    phone_html = f'<a href="{_e(site_link(phone, base))}">{_e(phone)}</a><br>' if phone else ''
    footer = (f'<footer><div class="wrap"><div><b style="color:#fff">{_e(brand_name)}</b><br>{_e(settings.get("address") or "")}</div>'
              f'<div>{phone_html}© {year} {_e(acct["name"])}</div></div></footer>')
    callbar = f'<div class="callbar"><a href="{_e(site_link(phone, base))}">📞 Call now</a><a href="sms:{_e(re.sub(r"[^0-9+]", "", phone))}">💬 Text us</a></div>' if phone and settings.get('callbar', True) else ''
    widget = ''
    if not preview and _acct(acct, 'chat_widget_enabled') not in (0, '0') and settings.get('chat_widget', True):
        widget = f'<script src="{_e(root)}/widget/{_e(ensure_widget_key(c, acct))}.js" async></script>'
    title = page['title'] if page['path'] else (settings.get('seo_title') or site['name'])
    desc = page['seo_description'] or settings.get('seo_description') or ''
    font_q = '&'.join('family=' + f.replace(' ', '+') + ':wght@400;500;600;700;800' for f in {hf, bf})
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_e(title)}</title><meta name="description" content="{_e(desc)}"><meta property="og:title" content="{_e(title)}"><meta property="og:description" content="{_e(desc)}">
{f'<meta property="og:image" content="{_e(logo)}">' if logo else ''}<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin><link href="https://fonts.googleapis.com/css2?{font_q}&display=swap" rel="stylesheet">
<style>:root{{--c:{theme['color']};--hf:'{hf}';--bf:'{bf}';{pal}}}{SITE_CSS}</style></head>
<body class="{'has-callbar' if callbar else ''}"><nav class="nav"><div class="wrap">{brand}<button class="menu-t" aria-label="Menu">☰</button><div class="links">{links}{cta}</div></div></nav>
{body}{footer}{callbar}<script>const ROOT={json.dumps(root)};{SITE_JS}</script>{widget}</body></html>"""


def site_row(c, s):
    d = dict(s)
    d['theme'] = clean_theme(json.loads(s['theme'] or '{}'))
    d['settings'] = json.loads(s['settings'] or '{}')
    d['url'] = f"{BASE_URL or request.host_url.rstrip('/')}/s/{s['slug']}"
    d['pages'] = [dict(p, blocks=json.loads(p['blocks'] or '[]')) for p in c.execute('SELECT * FROM site_pages WHERE site_id=? ORDER BY position, id', (s['id'],))]
    d['views'] = sum(p['views'] for p in d['pages'])
    form = c.execute('SELECT name FROM forms WHERE form_key=? AND account_id=?', (d['settings'].get('form_key', ''), s['account_id'])).fetchone()
    d['leads'] = c.execute("SELECT COUNT(*) FROM activity_log WHERE account_id=? AND type='form' AND detail=?", (s['account_id'], f"Submitted form: {form['name']}")).fetchone()[0] if form else 0
    return d


def unique_site_slug(c, name):
    base = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')[:40] or 'site'
    slug, n = base, 2
    while c.execute('SELECT 1 FROM sites WHERE slug=?', (slug,)).fetchone():
        slug = f'{base}-{n}'
        n += 1
    return slug


def template_site(info, kind):
    """Good-looking starter content without AI."""
    biz = info.get('business') or 'Your Business'
    city = info.get('city') or 'your area'
    services = [s.strip() for s in re.split(r'[,\n]', info.get('services') or '') if s.strip()][:6] or ['Service one', 'Service two', 'Service three']
    phone = info.get('phone') or ''
    what = info.get('industry') or 'local service'
    call = 'tel:' + re.sub(r'[^\d+]', '', phone) if phone else '#contact'
    icons = ['⭐', '🛠', '✅', '⚡', '🏆', '🤝']
    hero = {'type': 'hero', 'eyebrow': f'Trusted {what} in {city}', 'headline': f'{what.title()} in {city}, done right the first time' if info.get('city') else f'{what.title()} done right, the first time',
            'subheadline': info.get('description') or f'Fast, friendly, fully insured {what} for homes and businesses across {city}. Get a free quote today.',
            'button_text': 'Get a free quote', 'button_link': '#quote', 'button2_text': f'Call {phone}' if phone else '', 'button2_link': call, 'style': 'gradient'}
    feats = {'type': 'features', 'title': 'What we do', 'subtitle': f'Everything you need from one local team you can trust.',
             'items': [{'icon': icons[i % 6], 'title': s, 'text': f'Professional {s.lower()} with clear pricing and no surprises.'} for i, s in enumerate(services)]}
    stats = {'type': 'stats', 'items': [{'value': '5★', 'label': 'Average rating'}, {'value': '24h', 'label': 'Response time'}, {'value': '100%', 'label': 'Satisfaction guarantee'}, {'value': 'Local', 'label': f'Proudly serving {city}'}]}
    reviews = {'type': 'testimonials', 'title': 'What our customers say', 'items': [
        {'quote': f'{biz} showed up on time, explained everything and did a fantastic job. Highly recommend!', 'name': 'Sarah M.', 'detail': city},
        {'quote': 'Fair price, great communication and the work was spotless. We will be calling again.', 'name': 'James R.', 'detail': city},
        {'quote': 'Booked online, got a text confirmation and they took care of everything. So easy.', 'name': 'Linda K.', 'detail': city}]}
    form = {'type': 'form', 'id': 'quote', 'title': 'Get your free quote', 'text': 'Tell us what you need and we’ll text you back within minutes.', 'show_email': True, 'show_message': True,
            'button_text': 'Get my free quote', 'tags': 'website lead'}
    faq = {'type': 'faq', 'title': 'Frequently asked questions', 'items': [
        {'q': 'Do you offer free estimates?', 'a': 'Yes — every quote is free with no obligation.'},
        {'q': f'What areas do you serve?', 'a': f'We serve {city} and the surrounding areas.'},
        {'q': 'Are you licensed and insured?', 'a': 'Yes, fully licensed and insured for your peace of mind.'},
        {'q': 'How fast can you get here?', 'a': 'Most jobs are scheduled within a few days, and we offer priority service for urgent needs.'}]}
    cta = {'type': 'cta', 'headline': 'Ready to get started?', 'text': f'Join hundreds of happy customers in {city}.', 'button_text': 'Get a free quote', 'button_link': '#quote'}
    contact = {'type': 'contact', 'id': 'contact', 'title': 'Get in touch', 'phone': phone, 'email': info.get('email') or '', 'address': info.get('address') or '', 'hours': 'Mon–Sat: 8am – 6pm', 'show_map': bool(info.get('address'))}
    badges = {'type': 'logos', 'title': 'Why customers choose us', 'items': [{'text': 'Licensed & insured'}, {'text': 'Free estimates'}, {'text': 'Locally owned'}, {'text': 'Satisfaction guaranteed'}]}
    if kind == 'funnel':
        return [{'title': 'Get a quote', 'path': '', 'blocks': [dict(hero, button_link='#quote', button2_text=''), badges, form, reviews, faq]},
                {'title': 'Thank you', 'path': 'thank-you', 'blocks': [{'type': 'hero', 'style': 'light', 'headline': 'You’re all set! 🎉', 'subheadline': 'We got your request and will text you shortly. Want to skip the wait? Book a time below.'},
                                                                       {'type': 'calendar', 'title': 'Pick a time that works', 'text': ''}]}]
    return [{'title': 'Home', 'path': '', 'blocks': [hero, badges, feats, stats, reviews, form, faq, cta]},
            {'title': 'Services', 'path': 'services', 'blocks': [{'type': 'hero', 'style': 'light', 'headline': 'Our services', 'subheadline': f'{what.title()} solutions for {city}.'}, feats, cta]},
            {'title': 'About', 'path': 'about', 'blocks': [{'type': 'hero', 'style': 'light', 'headline': f'About {biz}', 'subheadline': 'Local, family-owned and proud of our work.'},
                                                          {'type': 'text', 'title': 'Our story', 'body': f'{biz} was founded to give {city} a {what} company that actually shows up, communicates and does great work. Every job gets our full attention.'}, stats, reviews]},
            {'title': 'Contact', 'path': 'contact', 'blocks': [contact, form]}]


SITE_AI_SYSTEM = """You are an expert conversion copywriter and web designer for local service businesses.
Return ONLY a JSON object, no commentary. Shape:
{"theme":{"color":"#RRGGBB","font":"Inter|Poppins|Montserrat|Playfair|Lora|Oswald|DM Sans|Merriweather"},
 "pages":[{"title":"Home","path":"","seo_description":"...","blocks":[ ...blocks... ]}]}
Block types and their fields (use only these):
hero{eyebrow,headline,subheadline,button_text,button_link,button2_text,button2_link,style:"gradient"|"light"}
features{title,subtitle,items:[{icon(single emoji),title,text}]}
text{title,body}
stats{items:[{value,label}]}
testimonials{title,items:[{quote,name,detail}]}
pricing{title,subtitle,items:[{name,price,period,features(newline separated),button_text,button_link,featured(bool)}]}
faq{title,items:[{q,a}]}
cta{headline,text,button_text,button_link}
form{id:"quote",title,text,show_email(bool),show_message(bool),button_text,success,tags}
calendar{title,text}
contact{id:"contact",title,phone,email,address,hours,show_map(bool)}
logos{title,items:[{text}]}
Rules: Specific, benefit-driven, plain-English copy for the business described; no lorem ipsum; no fake statistics beyond plausible soft claims
(like "Free estimates", "Licensed & insured"); testimonials must be clearly generic first-name + initial. Buttons link to "#quote" (the form) or "tel:+1..." or "/contact".
Every page that asks for action should include the form block. Keep each text under 60 words."""


@app.get('/api/sites')
@require_auth
def list_sites():
    c = db()
    rows = [site_row(c, s) for s in c.execute('SELECT * FROM sites WHERE account_id=? ORDER BY updated_at DESC', (g.account['id'],))]
    forms = [dict(form_key=r['form_key'], name=r['name']) for r in c.execute('SELECT form_key, name FROM forms WHERE account_id=? ORDER BY name', (g.account['id'],))]
    cals = [dict(slug=r['slug'], name=r['name']) for r in c.execute('SELECT slug, name FROM calendars WHERE account_id=? ORDER BY name', (g.account['id'],))]
    ai_ready = bool(g.account['ai_key']) or bool(get_config(c, 'platform_ai_key'))
    c.close()
    return jsonify({'sites': [dict(s, pages=[{k: p[k] for k in ('id', 'title', 'path', 'views')} for p in s['pages']]) for s in rows],
                    'block_types': BLOCK_TYPES, 'fonts': list(SITE_FONTS), 'forms': forms, 'calendars': cals, 'ai_ready': ai_ready, 'is_admin': is_agency_admin()})


@app.post('/api/sites')
@require_auth
def create_site():
    d = req_json()
    name = str(d.get('name') or '').strip()[:100]
    if not name:
        return err('Name your site')
    kind = 'funnel' if d.get('kind') == 'funnel' else 'website'
    info = {k: str(d.get(k) or '').strip()[:1500] for k in ('business', 'industry', 'city', 'services', 'phone', 'email', 'address', 'description', 'style')}
    info['business'] = info['business'] or g.account['name']
    pages, theme, ai_note = None, {'color': d.get('color') or '#2563eb', 'font': 'Inter'}, ''
    if d.get('use_ai'):
        prompt = (f"Build a {'single landing page funnel (an opt-in page plus a thank-you page with path thank-you that has a calendar block)' if kind == 'funnel' else 'website with pages Home, Services, About, Contact (paths: \"\", services, about, contact)'}"
                  f" for this business:\n" + '\n'.join(f'{k}: {v}' for k, v in info.items() if v) +
                  (f"\nBrand color preference: {d.get('color')}" if d.get('color') else ''))
        text, e = ai_complete(g.account, SITE_AI_SYSTEM, prompt, kind='site', max_tokens=8000, json_mode=True)
        data = extract_json(text) if text else None
        if data and isinstance(data.get('pages'), list) and data['pages']:
            pages = data['pages'][:8]
            theme = clean_theme(dict(data.get('theme') or {}, color=d.get('color') or (data.get('theme') or {}).get('color')))
        else:
            ai_note = e or 'The AI response could not be read, so a starter template was used.'
    if not pages:
        pages = template_site(info, kind)
    c = db()
    slug = unique_site_slug(c, d.get('slug') or name)
    fkey = 'site_' + secrets.token_hex(5)
    c.execute('INSERT INTO forms(account_id, form_key, name, created_at) VALUES (?, ?, ?, ?)', (g.account['id'], fkey, f'{name} (website)', now_iso()))
    settings = {'form_key': fkey, 'phone': info['phone'], 'address': info['address'], 'brand': info['business'], 'callbar': True, 'chat_widget': True,
                'seo_title': f"{info['business']}" + (f" | {info['industry'].title()} in {info['city']}" if info['industry'] and info['city'] else ''), 'seo_description': info['description'][:300]}
    sid = c.execute('INSERT INTO sites(account_id, name, slug, kind, theme, settings, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                    (g.account['id'], name, slug, kind, json.dumps(clean_theme(theme)), json.dumps(settings), 'draft', now_iso(), now_iso())).lastrowid
    used = set()
    for i, p in enumerate(pages):
        path = re.sub(r'[^a-z0-9-]+', '-', str(p.get('path') or '').lower()).strip('-')[:60] if i else ''
        while path in used:
            path = (path or 'page') + '-2'
        used.add(path)
        c.execute('INSERT INTO site_pages(site_id, title, path, position, blocks, seo_description, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                  (sid, str(p.get('title') or 'Page')[:80], path, i, json.dumps(clean_blocks(p.get('blocks'))), str(p.get('seo_description') or '')[:300], now_iso(), now_iso()))
    c.commit()
    out = site_row(c, c.execute('SELECT * FROM sites WHERE id=?', (sid,)).fetchone())
    c.close()
    return jsonify({'site': out, 'ai_note': ai_note, 'used_ai': bool(d.get('use_ai')) and not ai_note}), 201


def _my_site(c, site_id):
    return c.execute('SELECT * FROM sites WHERE id=? AND account_id=?', (site_id, g.account['id'])).fetchone()


@app.get('/api/sites/<int:site_id>')
@require_auth
def get_site(site_id):
    c = db()
    s = _my_site(c, site_id)
    out = site_row(c, s) if s else None
    c.close()
    return jsonify({'site': out}) if out else err('Not found', 404)


@app.patch('/api/sites/<int:site_id>')
@require_auth
def update_site(site_id):
    d = req_json()
    c = db()
    s = _my_site(c, site_id)
    if not s:
        c.close()
        return err('Not found', 404)
    sets, vals = [], []
    if 'name' in d and str(d['name']).strip():
        sets.append('name=?'), vals.append(str(d['name']).strip()[:100])
    if 'slug' in d:
        slug = re.sub(r'[^a-z0-9-]+', '-', str(d['slug']).lower()).strip('-')[:60]
        if not slug:
            c.close()
            return err('Enter a web address')
        if slug != s['slug'] and c.execute('SELECT 1 FROM sites WHERE slug=?', (slug,)).fetchone():
            c.close()
            return err('That address is taken — try another')
        sets.append('slug=?'), vals.append(slug)
    if 'theme' in d:
        sets.append('theme=?'), vals.append(json.dumps(clean_theme(d['theme'])))
    if 'settings' in d and isinstance(d['settings'], dict):
        cur = json.loads(s['settings'] or '{}')
        for k in ('form_key', 'phone', 'address', 'brand', 'seo_title', 'seo_description'):
            if k in d['settings']:
                cur[k] = str(d['settings'][k] or '')[:500]
        for k in ('callbar', 'chat_widget'):
            if k in d['settings']:
                cur[k] = bool(d['settings'][k])
        sets.append('settings=?'), vals.append(json.dumps(cur))
    if d.get('status') in ('draft', 'published'):
        sets.append('status=?'), vals.append(d['status'])
    if sets:
        c.execute(f"UPDATE sites SET {', '.join(sets)}, updated_at=? WHERE id=?", vals + [now_iso(), site_id])
        c.commit()
    out = site_row(c, c.execute('SELECT * FROM sites WHERE id=?', (site_id,)).fetchone())
    c.close()
    return jsonify({'site': out})


@app.delete('/api/sites/<int:site_id>')
@require_auth
def delete_site(site_id):
    c = db()
    if not _my_site(c, site_id):
        c.close()
        return err('Not found', 404)
    c.execute('DELETE FROM site_pages WHERE site_id=?', (site_id,))
    c.execute('DELETE FROM sites WHERE id=?', (site_id,))
    c.commit()
    c.close()
    return jsonify({'ok': True})


@app.post('/api/sites/<int:site_id>/pages')
@require_auth
def add_site_page(site_id):
    d = req_json()
    c = db()
    if not _my_site(c, site_id):
        c.close()
        return err('Not found', 404)
    title = str(d.get('title') or '').strip()[:80] or 'New page'
    path = re.sub(r'[^a-z0-9-]+', '-', str(d.get('path') or title).lower()).strip('-')[:60] or 'page'
    base, n = path, 2
    while c.execute('SELECT 1 FROM site_pages WHERE site_id=? AND path=?', (site_id, path)).fetchone():
        path = f'{base}-{n}'
        n += 1
    pos = c.execute('SELECT COALESCE(MAX(position), 0) + 1 FROM site_pages WHERE site_id=?', (site_id,)).fetchone()[0]
    blocks = d.get('blocks') or [{'type': 'hero', 'style': 'light', 'headline': title}]
    pid = c.execute('INSERT INTO site_pages(site_id, title, path, position, blocks, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)',
                    (site_id, title, path, pos, json.dumps(clean_blocks(blocks)), now_iso(), now_iso())).lastrowid
    c.execute('UPDATE sites SET updated_at=? WHERE id=?', (now_iso(), site_id))
    c.commit()
    c.close()
    return jsonify({'id': pid, 'path': path}), 201


@app.patch('/api/sites/<int:site_id>/pages/<int:page_id>')
@require_auth
def update_site_page(site_id, page_id):
    d = req_json()
    c = db()
    if not _my_site(c, site_id):
        c.close()
        return err('Not found', 404)
    p = c.execute('SELECT * FROM site_pages WHERE id=? AND site_id=?', (page_id, site_id)).fetchone()
    if not p:
        c.close()
        return err('Page not found', 404)
    sets, vals = [], []
    if 'blocks' in d:
        sets.append('blocks=?'), vals.append(json.dumps(clean_blocks(d['blocks'])))
    if 'title' in d and str(d['title']).strip():
        sets.append('title=?'), vals.append(str(d['title']).strip()[:80])
    if 'seo_description' in d:
        sets.append('seo_description=?'), vals.append(str(d['seo_description'] or '')[:300])
    if 'path' in d and p['path'] != '':
        path = re.sub(r'[^a-z0-9-]+', '-', str(d['path']).lower()).strip('-')[:60]
        if not path:
            c.close()
            return err('Enter a page address')
        if path != p['path'] and c.execute('SELECT 1 FROM site_pages WHERE site_id=? AND path=?', (site_id, path)).fetchone():
            c.close()
            return err('Another page already uses that address')
        sets.append('path=?'), vals.append(path)
    if sets:
        c.execute(f"UPDATE site_pages SET {', '.join(sets)}, updated_at=? WHERE id=?", vals + [now_iso(), page_id])
        c.execute('UPDATE sites SET updated_at=? WHERE id=?', (now_iso(), site_id))
        c.commit()
    c.close()
    return jsonify({'ok': True})


@app.delete('/api/sites/<int:site_id>/pages/<int:page_id>')
@require_auth
def delete_site_page(site_id, page_id):
    c = db()
    if not _my_site(c, site_id):
        c.close()
        return err('Not found', 404)
    p = c.execute('SELECT * FROM site_pages WHERE id=? AND site_id=?', (page_id, site_id)).fetchone()
    if not p:
        c.close()
        return err('Page not found', 404)
    if p['path'] == '':
        c.close()
        return err("The home page can't be deleted")
    c.execute('DELETE FROM site_pages WHERE id=?', (page_id,))
    c.commit()
    c.close()
    return jsonify({'ok': True})


@app.post('/api/sites/<int:site_id>/render')
@require_auth
def render_site_preview(site_id):
    """Live preview of unsaved edits (HTML for the editor's iframe)."""
    d = req_json()
    c = db()
    s = _my_site(c, site_id)
    if not s:
        c.close()
        return err('Not found', 404)
    pages = c.execute('SELECT * FROM site_pages WHERE site_id=? ORDER BY position, id', (site_id,)).fetchall()
    page = next((p for p in pages if p['id'] == d.get('page_id')), pages[0] if pages else None)
    html = render_site_page(c, s, page, pages, preview=True, blocks=d.get('blocks'), theme=d.get('theme'))
    c.close()
    return Response(html, mimetype='text/html')


@app.post('/api/sites/<int:site_id>/ai-block')
@require_auth
def ai_rewrite_block(site_id):
    """Rewrite one section with AI from a short instruction."""
    d = req_json()
    c = db()
    s = _my_site(c, site_id)
    c.close()
    if not s:
        return err('Not found', 404)
    blk = clean_blocks([d.get('block')])
    if not blk:
        return err('Unknown section')
    instr = str(d.get('instruction') or 'Make it more compelling and specific.')[:500]
    settings = json.loads(s['settings'] or '{}')
    text, e = ai_complete(g.account, SITE_AI_SYSTEM.replace('Return ONLY a JSON object, no commentary. Shape:', 'Return ONLY the rewritten block as a JSON object with the same "type". Reference shape of a full site:'),
                          f"Business: {settings.get('brand') or s['name']}\nInstruction: {instr}\nBlock to rewrite:\n{json.dumps(blk[0])}", kind='site-block', max_tokens=2500, json_mode=True)
    out = extract_json(text) if text else None
    nb = clean_blocks([dict(out, type=blk[0]['type'], id=blk[0]['id'])]) if isinstance(out, dict) else []
    if not nb:
        return err(e or 'The AI response could not be read — try again', 502)
    return jsonify({'block': nb[0]})


def _public_site_page(slug, path):
    c = db()
    s = c.execute("SELECT s.* FROM sites s JOIN accounts a ON a.id=s.account_id WHERE s.slug=? AND a.active=1", (slug,)).fetchone()
    if not s or s['status'] != 'published':
        c.close()
        return Response('<h2 style="font-family:sans-serif;text-align:center;margin-top:60px">This site is not published yet.</h2>', 404, mimetype='text/html')
    pages = c.execute('SELECT * FROM site_pages WHERE site_id=? ORDER BY position, id', (s['id'],)).fetchall()
    page = next((p for p in pages if p['path'] == path), None)
    if not page:
        c.close()
        return Response('<h2 style="font-family:sans-serif;text-align:center;margin-top:60px">Page not found.</h2>', 404, mimetype='text/html')
    if not BOT_UA_RE.search(request.headers.get('User-Agent', '')):
        c.execute('UPDATE site_pages SET views=views+1 WHERE id=?', (page['id'],))
        c.commit()
    html = render_site_page(c, s, page, pages)
    c.close()
    resp = Response(html, mimetype='text/html')
    resp.headers['Content-Security-Policy'] = "default-src 'self'; img-src * data:; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; script-src 'self' 'unsafe-inline'; frame-src *; connect-src 'self'; form-action 'self'; base-uri 'none'"
    return resp


@app.get('/s/<slug>')
def public_site_home(slug):
    return _public_site_page(slug, '')


@app.get('/s/<slug>/<path:path>')
def public_site_path(slug, path):
    return _public_site_page(slug, path.strip('/'))


# --- Web chat widget ---

def ensure_widget_key(c, acct):
    k = _acct(acct, 'widget_key')
    if not k:
        k = secrets.token_urlsafe(9).replace('-', 'x').replace('_', 'z')
        c.execute('UPDATE accounts SET widget_key=? WHERE id=?', (k, acct['id']))
        c.commit()
    return k


WIDGET_JS = r"""(function(){if(window.__koldChat)return;window.__koldChat=1;var R=%(root)s,K=%(key)s,C=%(color)s,G=%(greet)s,B=%(biz)s;
var s=document.createElement('style');s.textContent='.kc-b{position:fixed;right:20px;bottom:20px;z-index:2147483000;width:60px;height:60px;border-radius:50%%;background:'+C+';color:#fff;border:0;box-shadow:0 8px 24px rgba(0,0,0,.25);cursor:pointer;font-size:28px;display:flex;align-items:center;justify-content:center}.kc-p{position:fixed;right:20px;bottom:92px;z-index:2147483000;width:340px;max-width:calc(100vw - 40px);background:#fff;border-radius:16px;box-shadow:0 18px 50px rgba(0,0,0,.25);overflow:hidden;font:14px/1.45 system-ui,-apple-system,Segoe UI,sans-serif;color:#111;display:none}.kc-p.o{display:block}.kc-h{background:'+C+';color:#fff;padding:16px 18px}.kc-h b{display:block;font-size:16px}.kc-f{padding:14px 18px;display:grid;gap:8px}.kc-f input,.kc-f textarea{width:100%%;box-sizing:border-box;padding:10px 12px;border:1px solid #d6d9e0;border-radius:10px;font:inherit}.kc-f button{background:'+C+';color:#fff;border:0;border-radius:10px;padding:11px;font-weight:700;cursor:pointer;font:inherit;font-weight:700}.kc-s{font-size:11px;color:#777}.kc-ok{padding:28px 18px;text-align:center}';document.head.appendChild(s);
var b=document.createElement('button');b.className='kc-b';b.setAttribute('aria-label','Text us');b.innerHTML='&#128172;';var p=document.createElement('div');p.className='kc-p';
p.innerHTML='<div class="kc-h"><b></b><span></span></div><form class="kc-f"><input name="name" placeholder="Name" required><input name="phone" type="tel" placeholder="Mobile phone" required><textarea name="message" rows="3" placeholder="Message" required></textarea><button type="submit">Send</button><div class="kc-s"></div></form>';
p.querySelector('b').textContent=B;p.querySelector('.kc-h span').textContent=G;p.querySelector('.kc-s').textContent='By submitting, you agree to receive text messages from '+B+'. Msg & data rates may apply. Reply STOP to opt out.';
b.onclick=function(){p.classList.toggle('o')};document.body.appendChild(p);document.body.appendChild(b);
p.querySelector('form').onsubmit=function(e){e.preventDefault();var f=e.target,btn=f.querySelector('button');btn.disabled=true;var d={};new FormData(f).forEach(function(v,k){d[k]=v});d.page=location.href;
fetch(R+'/api/public/chat/'+K,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(d)}).then(function(r){return r.json().then(function(j){if(!r.ok)throw new Error(j.error||'Error');
p.innerHTML='<div class="kc-h"><b></b></div><div class="kc-ok">&#9989; Thanks! We just got your message and will text you back at <b></b> shortly.</div>';p.querySelector('.kc-h b').textContent=B;p.querySelector('.kc-ok b').textContent=d.phone})}).catch(function(x){btn.disabled=false;f.querySelector('.kc-s').textContent=x.message})}})();"""


@app.get('/widget/<key>.js')
def widget_js(key):
    c = db()
    acct = c.execute('SELECT * FROM accounts WHERE widget_key=? AND active=1', (key,)).fetchone()
    c.close()
    if not acct or _acct(acct, 'chat_widget_enabled') in (0, '0'):
        return Response('/* chat widget disabled */', mimetype='application/javascript')
    color = _acct(acct, 'chat_widget_color') or '#2563eb'
    if not re.fullmatch(r'#[0-9a-fA-F]{6}', color):
        color = '#2563eb'
    js_ = WIDGET_JS % {'root': json.dumps(BASE_URL or request.host_url.rstrip('/')), 'key': json.dumps(key), 'color': json.dumps(color),
                       'greet': json.dumps(_acct(acct, 'chat_widget_greeting') or 'Hi there! Have a question? Text us here.'), 'biz': json.dumps(acct['name'])}
    resp = Response(js_, mimetype='application/javascript')
    resp.headers['Cache-Control'] = 'public, max-age=300'
    return resp


DEFAULT_CHAT_REPLY = 'Hi {{contact.first_name|there}}, thanks for reaching out to {{location.name}}! We got your message and will reply right here by text shortly.'


@app.route('/api/public/chat/<key>', methods=['POST', 'OPTIONS'])
def public_chat(key):
    if request.method == 'OPTIONS':
        return _cors(Response('', 204))
    if not public_rate_ok('chat', 6, 600):
        return _cors(jsonify({'error': 'Too many messages — please try again in a few minutes.'})), 429
    c = db()
    acct = c.execute('SELECT * FROM accounts WHERE widget_key=? AND active=1', (key,)).fetchone()
    if not acct or _acct(acct, 'chat_widget_enabled') in (0, '0'):
        c.close()
        return _cors(jsonify({'error': 'Chat is not available'})), 404
    d = req_json()
    name, message = str(d.get('name') or '').strip()[:120], str(d.get('message') or '').strip()[:2000]
    phone = normalize_phone(str(d.get('phone') or ''))
    if not phone or not message:
        c.close()
        return _cors(jsonify({'error': 'Enter your mobile number and a message'})), 400
    aid = acct['id']
    parts = name.split(' ', 1)
    existing = find_duplicate(c, aid, phone, None)
    created = False
    if existing:
        cid = existing['id']
        if name and not existing['first_name']:
            c.execute('UPDATE contacts SET first_name=?, last_name=?, name=? WHERE id=?', (parts[0], parts[1] if len(parts) > 1 else '', name, cid))
    else:
        cols, _ = contact_columns({'first_name': parts[0], 'last_name': parts[1] if len(parts) > 1 else '', 'phone': phone}, strict=False)
        cols['source'] = 'web chat'
        cid, created = insert_contact(c, aid, cols), True
    page = str(d.get('page') or '')[:300]
    log_activity(c, cid, aid, 'webchat', f'Web chat: {message[:250]}' + (f' (from {page})' if page else ''))
    conv = get_or_create_conversation(c, aid, cid)
    now = now_iso()
    c.execute("INSERT INTO messages(conversation_id, direction, body, sent_at, status, channel) VALUES (?, 'inbound', ?, ?, 'received', 'webchat')", (conv['id'], message, now))
    c.execute('UPDATE conversations SET last_message=?, last_direction=?, last_at=?, unread=unread+1 WHERE id=?', (message, 'inbound', now, conv['id']))
    c.execute('UPDATE contacts SET last_activity_at=? WHERE id=?', (now, cid))
    added = add_tags(c, aid, cid, ['web chat'])
    c.commit()
    c.close()
    reply = _acct(acct, 'chat_widget_reply') or DEFAULT_CHAT_REPLY
    threading.Thread(target=deliver_sms, args=(acct, cid, reply), kwargs={'source': 'web chat auto-reply'}, daemon=True).start()
    if created:
        trigger_workflows('contact_created', cid, aid)
    trigger_workflows('customer_replied', cid, aid, {'body': message, 'channel': 'webchat'})
    for t in added:
        trigger_workflows('tag_added', cid, aid, {'tag': t})
    return _cors(jsonify({'ok': True}))


# --- Reputation management (review requests) ---

DEFAULT_REVIEW_MESSAGE = 'Hi {{contact.first_name|there}}, thanks for choosing {{location.name}}! Would you take 30 seconds to tell us how we did? {{review_link}}'
REVIEW_TOKEN_RE = re.compile(r'\{\{\s*review_link\s*\}\}', re.I)


def expand_review_links(c, account_id, contact_id, text, channel='sms'):
    if not text or 'review_link' not in text:
        return text
    def rep(_m):
        code = secrets.token_urlsafe(6).replace('-', 'x').replace('_', 'z')
        c.execute('INSERT INTO review_requests(account_id, contact_id, code, channel, sent_at) VALUES (?, ?, ?, ?, ?)', (account_id, contact_id, code, channel, now_iso()))
        return f"{BASE_URL or 'http://localhost:5000'}/r/{code}"
    return REVIEW_TOKEN_RE.sub(rep, text)


def send_review_request(account, contact_id, channel='sms'):
    msg = _acct(account, 'review_message') or DEFAULT_REVIEW_MESSAGE
    if 'review_link' not in msg:
        msg += ' {{review_link}}'
    if channel == 'email':
        return deliver_email(account, contact_id, f"How did we do, {{{{contact.first_name|there}}}}?", msg, source='review request')
    return deliver_sms(account, contact_id, msg, source='review request')


REVIEW_HTML = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{{ business }}</title>
<style>body{margin:0;font-family:system-ui,-apple-system,Segoe UI,sans-serif;background:#f4f6fb;color:#111;display:flex;min-height:100vh;align-items:center;justify-content:center}
.c{background:#fff;max-width:440px;width:calc(100% - 32px);border-radius:18px;padding:34px 28px;box-shadow:0 12px 40px rgba(0,0,0,.08);text-align:center}h1{font-size:22px;margin:0 0 6px}p{color:#5b6476}
.stars{display:flex;justify-content:center;gap:6px;margin:22px 0}.stars button{font-size:44px;background:none;border:0;cursor:pointer;color:#d3d7df;padding:0;transition:transform .1s}.stars button.on{color:#f5b301}.stars button:hover{transform:scale(1.12)}
textarea{width:100%;box-sizing:border-box;border:1px solid #d6d9e0;border-radius:12px;padding:12px;font:inherit;min-height:110px}.btn{background:{{ color }};color:#fff;border:0;border-radius:10px;padding:13px 20px;font-weight:700;font-size:15px;cursor:pointer;width:100%;margin-top:12px}.hide{display:none}</style></head>
<body><div class="c"><div id="s1"><h1>How was your experience with {{ business }}?</h1><p>Tap a star to rate us.</p><div class="stars">{% for i in range(1,6) %}<button data-r="{{ i }}" aria-label="{{ i }} stars">★</button>{% endfor %}</div></div>
<div id="s2" class="hide"><h1>We’re sorry we missed the mark</h1><p>Tell us what happened — this goes straight to the owner, and we’d like to make it right.</p><textarea id="fb" placeholder="What could we have done better?"></textarea><button class="btn" id="send">Send feedback</button></div>
<div id="s3" class="hide"><h1>Thank you! 🙏</h1><p id="s3t">Your feedback was sent to the owner.</p></div></div>
<script>let rating=0;const go=(b)=>fetch(location.pathname,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)}).then(r=>r.json());
document.querySelectorAll('.stars button').forEach(b=>{b.onmouseenter=()=>document.querySelectorAll('.stars button').forEach(x=>x.classList.toggle('on',+x.dataset.r<=+b.dataset.r));
b.onclick=async()=>{rating=+b.dataset.r;const j=await go({rating});if(j.redirect){document.getElementById('s1').innerHTML='<h1>Thank you! 🙌</h1><p>Taking you to leave a quick public review…</p>';location.href=j.redirect}else if(j.ask_feedback){s1.classList.add('hide');s2.classList.remove('hide')}else{s1.classList.add('hide');s3.classList.remove('hide');s3t.textContent='We really appreciate it!'}}});
document.getElementById('send').onclick=async()=>{await go({rating,feedback:fb.value});s2.classList.add('hide');s3.classList.remove('hide')};</script></body></html>"""


@app.route('/r/<code>', methods=['GET', 'POST'])
def review_page(code):
    c = db()
    rr = c.execute('SELECT * FROM review_requests WHERE code=?', (code,)).fetchone()
    if not rr:
        c.close()
        return ('Link not found', 404)
    acct = c.execute('SELECT * FROM accounts WHERE id=?', (rr['account_id'],)).fetchone()
    if request.method == 'GET':
        if not rr['opened_at'] and not BOT_UA_RE.search(request.headers.get('User-Agent', '')) and request.headers.get('User-Agent'):
            c.execute('UPDATE review_requests SET opened_at=? WHERE id=?', (now_iso(), rr['id']))
            c.commit()
        c.close()
        return render_template_string(REVIEW_HTML, business=acct['name'], color=_acct(acct, 'chat_widget_color') or '#2563eb')
    d = req_json()
    try:
        rating = max(1, min(5, int(d.get('rating') or 0)))
    except (TypeError, ValueError):
        c.close()
        return jsonify({'error': 'Pick a rating'}), 400
    threshold = int(_acct(acct, 'review_threshold') or 4)
    link = _acct(acct, 'review_link')
    feedback = str(d.get('feedback') or '').strip()[:3000]
    now = now_iso()
    first_rating = not rr['rating']
    c.execute('UPDATE review_requests SET rating=?, rated_at=?, opened_at=CASE WHEN opened_at=\'\' THEN ? ELSE opened_at END WHERE id=?', (rating, now, now, rr['id']))
    fire, out = None, {'ok': True}
    if rating >= threshold and link:
        c.execute('UPDATE review_requests SET went_to_google=1 WHERE id=?', (rr['id'],))
        if first_rating:
            log_activity(c, rr['contact_id'], acct['id'], 'review', f'Rated {rating}★ and was sent to leave a public review')
            fire = 'positive'
        out['redirect'] = link
    elif rating < threshold:
        if feedback:
            c.execute('UPDATE review_requests SET feedback=? WHERE id=?', (feedback, rr['id']))
            c.execute('INSERT INTO notes(contact_id, account_id, body, created_at) VALUES (?, ?, ?, ?)', (rr['contact_id'], acct['id'], f'Private review feedback ({rating}★):\n{feedback}', now))
            log_activity(c, rr['contact_id'], acct['id'], 'review', f'Left {rating}★ private feedback: {feedback[:200]}')
            fire = 'negative'
        else:
            out['ask_feedback'] = True
    elif first_rating:
        log_activity(c, rr['contact_id'], acct['id'], 'review', f'Rated {rating}★')
        fire = 'positive'
    c.commit()
    c.close()
    if fire:
        if fire == 'negative':
            add = db()
            added = add_tags(add, acct['id'], rr['contact_id'], ['unhappy customer'])
            add.commit()
            add.close()
            if acct['business_email']:
                threading.Thread(target=send_email, args=(acct['business_email'], f'⚠ {rating}★ private feedback from a customer', f'A customer left {rating}★ feedback:\n\n{feedback}\n\nOpen KoldEmail CRM → Reputation to follow up.'), daemon=True).start()
            for t in added:
                trigger_workflows('tag_added', rr['contact_id'], acct['id'], {'tag': t})
        threading.Thread(target=trigger_workflows, args=('review_submitted', rr['contact_id'], acct['id'], {'rating': rating, 'sentiment': fire}), daemon=True).start()
    return jsonify(out)


@app.get('/api/reputation')
@require_auth
def reputation_overview():
    aid = g.account['id']
    c = db()
    one = lambda q, a=(): c.execute(q, a).fetchone()[0] or 0
    out = {
        'sent': one('SELECT COUNT(*) FROM review_requests WHERE account_id=?', (aid,)),
        'opened': one("SELECT COUNT(*) FROM review_requests WHERE account_id=? AND opened_at<>''", (aid,)),
        'rated': one('SELECT COUNT(*) FROM review_requests WHERE account_id=? AND rating>0', (aid,)),
        'avg_rating': round(c.execute('SELECT AVG(rating) FROM review_requests WHERE account_id=? AND rating>0', (aid,)).fetchone()[0] or 0, 2),
        'to_google': one('SELECT COUNT(*) FROM review_requests WHERE account_id=? AND went_to_google=1', (aid,)),
        'private': one("SELECT COUNT(*) FROM review_requests WHERE account_id=? AND feedback<>''", (aid,)),
        'review_link': _acct(g.account, 'review_link'), 'review_message': _acct(g.account, 'review_message') or DEFAULT_REVIEW_MESSAGE,
        'review_threshold': int(_acct(g.account, 'review_threshold') or 4),
        'recent': [dict(r) for r in c.execute("""SELECT rr.*, ct.name AS contact_name, ct.phone FROM review_requests rr LEFT JOIN contacts ct ON ct.id=rr.contact_id
                                                  WHERE rr.account_id=? ORDER BY rr.id DESC LIMIT 100""", (aid,))],
    }
    c.close()
    return jsonify(out)


# --- Missed-call text back (Twilio Voice) ---

DEFAULT_MISSED_CALL_MESSAGE = 'Hi, this is {{location.name}} — sorry we missed your call! How can we help? You can reply right here by text.'
TWIML = lambda inner: ('<?xml version="1.0" encoding="UTF-8"?><Response>' + inner + '</Response>', 200, {'Content-Type': 'text/xml'})


def missed_call_text_back(acct, from_phone, call_sid):
    c = db()
    aid = acct['id']
    recent = c.execute('SELECT 1 FROM calls WHERE account_id=? AND from_phone=? AND texted_back=1 AND created_at>=?',
                       (aid, from_phone, to_iso(now_dt() - timedelta(minutes=30)))).fetchone()
    contact = c.execute('SELECT * FROM contacts WHERE account_id=? AND phone=? ORDER BY id LIMIT 1', (aid, from_phone)).fetchone()
    created = False
    if not contact:
        cid = insert_contact(c, aid, {'phone': from_phone, 'source': 'missed call'})
        created = True
    else:
        cid = contact['id']
    log_activity(c, cid, aid, 'call', 'Missed call')
    c.execute("UPDATE calls SET status='missed', contact_id=?, texted_back=? WHERE call_sid=?", (cid, 0 if recent else 1, call_sid))
    c.commit()
    c.close()
    if not recent:
        deliver_sms(acct, cid, _acct(acct, 'missed_call_message') or DEFAULT_MISSED_CALL_MESSAGE, source='missed-call text back')
    if created:
        trigger_workflows('contact_created', cid, aid)
    trigger_workflows('missed_call', cid, aid, {'from': from_phone})


def _voice_account():
    to_phone = normalize_phone(request.form.get('To', '') or request.form.get('Called', ''))
    c = db()
    acct = c.execute('SELECT * FROM accounts WHERE twilio_phone=? AND active=1 ORDER BY id LIMIT 1', (to_phone,)).fetchone() if to_phone else None
    c.close()
    return acct


@app.post('/webhooks/voice/twilio')
def twilio_voice():
    acct = _voice_account()
    if not acct:
        return TWIML('<Say>This number is not in service.</Say><Hangup/>')
    if not twilio_signature_ok(acct['twilio_token']):
        return ('Invalid signature', 403)
    from_phone = normalize_phone(request.form.get('From', ''))
    sid = request.form.get('CallSid', '')[:64]
    c = db()
    c.execute("INSERT INTO calls(account_id, call_sid, from_phone, status, created_at) VALUES (?, ?, ?, 'ringing', ?)", (acct['id'], sid, from_phone, now_iso()))
    c.commit()
    c.close()
    fwd = normalize_phone(_acct(acct, 'missed_call_forward') or '')
    if fwd:
        action = (BASE_URL or request.host_url.rstrip('/')) + '/webhooks/voice/twilio/after'
        return TWIML(f'<Dial timeout="20" action="{_e(action)}" method="POST" callerId="{_e(acct["twilio_phone"])}"><Number>{_e(fwd)}</Number></Dial>')
    if from_phone and _acct(acct, 'missed_call_enabled'):
        threading.Thread(target=missed_call_text_back, args=(acct, from_phone, sid), daemon=True).start()
    return TWIML(f'<Say>Thanks for calling {_e(acct["name"])}. Sorry we can\'t pick up right now. We\'ll text you right back.</Say><Hangup/>')


@app.post('/webhooks/voice/twilio/after')
def twilio_voice_after():
    acct = _voice_account()
    if not acct:
        return TWIML('<Hangup/>')
    if not twilio_signature_ok(acct['twilio_token']):
        return ('Invalid signature', 403)
    status = request.form.get('DialCallStatus', '')
    sid = request.form.get('CallSid', '')[:64]
    from_phone = normalize_phone(request.form.get('From', ''))
    if status == 'completed':
        c = db()
        c.execute("UPDATE calls SET status='answered', duration=? WHERE call_sid=?", (int(request.form.get('DialCallDuration') or 0), sid))
        c.commit()
        c.close()
        return TWIML('<Hangup/>')
    if from_phone and _acct(acct, 'missed_call_enabled'):
        threading.Thread(target=missed_call_text_back, args=(acct, from_phone, sid), daemon=True).start()
    return TWIML(f'<Say>Sorry we missed you. We\'ll text you right back.</Say><Hangup/>')


@app.post('/api/settings/missed-call/connect')
@require_auth
def connect_missed_call():
    """Point the sub-account's Twilio number's Voice webhook at KoldEmail."""
    a = g.account
    if not (a['twilio_sid'] and a['twilio_token'] and a['twilio_phone']):
        return err('Missed-call text back needs a Twilio number — connect Twilio in Settings → Phone & SMS first.')
    url = (BASE_URL or request.host_url.rstrip('/')) + '/webhooks/voice/twilio'
    try:
        r = requests.get(f"https://api.twilio.com/2010-04-01/Accounts/{a['twilio_sid']}/IncomingPhoneNumbers.json", auth=(a['twilio_sid'], a['twilio_token']),
                         params={'PhoneNumber': a['twilio_phone']}, timeout=20)
        if not r.ok:
            return err(f'Twilio: {_resp_error(r)}', 502)
        nums = r.json().get('incoming_phone_numbers') or []
        if not nums:
            return err(f"{a['twilio_phone']} isn't in this Twilio account")
        u = requests.post(f"https://api.twilio.com/2010-04-01/Accounts/{a['twilio_sid']}/IncomingPhoneNumbers/{nums[0]['sid']}.json",
                          auth=(a['twilio_sid'], a['twilio_token']), data={'VoiceUrl': url, 'VoiceMethod': 'POST'}, timeout=20)
        if not u.ok:
            return err(f'Twilio: {_resp_error(u)}', 502)
    except requests.RequestException as e:
        return err(f'Could not reach Twilio: {e}', 502)
    return jsonify({'ok': True, 'voice_url': url})


def email_reply_worker():
    while True:
        time.sleep(IMAP_POLL_SECONDS)
        try:
            c = db()
            rows = c.execute("SELECT id, imap_status FROM accounts WHERE active=1 AND imap_enabled=1 AND imap_host<>''").fetchall()
            c.close()
            for r in rows:
                st = r['imap_status'] or ''
                if st.startswith('error'):
                    when = parse_iso(st.rsplit(' · ', 1)[-1]) if ' · ' in st else None
                    if when and now_dt() - when < timedelta(minutes=30):
                        continue  # back off after a failed login so the provider doesn't lock the mailbox
                poll_account_inbox(r['id'])
        except Exception as e:
            print(f'[IMAP] worker error: {e}', flush=True)


# =====================================================================
# Import from HighLevel (GoHighLevel / LeadConnector API)
# =====================================================================
# The Private Integration token is only ever held in memory for the length of the import;
# it is never written to the database or the logs.
GHL_BASE = os.environ.get('GHL_API_BASE', 'https://services.leadconnectorhq.com').rstrip('/')  # override only for local testing
GHL_V2, GHL_V3 = '2021-07-28', 'v3'
GHL_SECTIONS = [('profile', 'Business profile'), ('custom_fields', 'Custom fields'), ('tags', 'Tags'), ('contacts', 'Contacts'),
                ('pipelines', 'Pipelines & opportunities'), ('calendars', 'Calendars'), ('links', 'Trigger links'), ('templates', 'SMS templates'),
                ('workflows', 'Workflows'), ('notes', 'Contact notes'), ('messages', 'Conversation history')]
GHL_SECTION_KEYS = [k for k, _ in GHL_SECTIONS]
GHL_PAGE = 100
_ghl_lock = threading.Lock()
_ghl_running = {}


def _ghl_http(method, url, **kw):
    """Single HTTP entry point for HighLevel (patched in tests)."""
    kw.setdefault('timeout', 45)
    return requests.request(method, url, **kw)


def _ghl_sleep(seconds):
    time.sleep(seconds)


class GHLError(Exception):
    def __init__(self, msg, status=0, code=''):
        super().__init__(msg)
        self.status, self.code = status, code


def _ghl_friendly(status, msg, code):
    if code == 'WORKFLOW_API_NOT_ENABLED_FOR_LOCATION':
        return 'HighLevel has not switched on workflow export for this sub-account'
    if status == 401:
        return 'HighLevel refused the token — it is wrong, expired, or missing this permission'
    if status == 403:
        return 'The token is not allowed to read this — add the permission in HighLevel'
    return str(msg or f'HighLevel error {status}')[:300]


class GHLClient:
    def __init__(self, token, location_id):
        self.token, self.loc, self.calls = token, location_id, 0

    def call(self, method, path, params=None, body=None, version=GHL_V2):
        last = None
        for attempt in range(6):
            try:
                r = _ghl_http(method, GHL_BASE + path, params=params, json=body,
                              headers={'Authorization': f'Bearer {self.token}', 'Version': version, 'Accept': 'application/json'})
            except requests.RequestException as e:
                last = GHLError(f'Could not reach HighLevel ({e.__class__.__name__})')
                _ghl_sleep(2 + attempt)
                continue
            self.calls += 1
            if r.status_code == 429:
                try:
                    wait = float(r.headers.get('Retry-After') or 0)
                except (TypeError, ValueError):
                    wait = 0
                last = GHLError('HighLevel is rate-limiting this token — wait a few minutes and run the import again', 429)
                _ghl_sleep(min(max(wait, 3 + attempt * 3), 30))
                continue
            if r.status_code >= 500:
                last = GHLError(f'HighLevel had a temporary error ({r.status_code})', r.status_code)
                if attempt >= 2:
                    break
                _ghl_sleep(2 + attempt)
                continue
            try:
                d = r.json()
            except ValueError:
                d = {}
            if r.status_code >= 400:
                d = d if isinstance(d, dict) else {}
                msg = d.get('message') or d.get('error') or ''
                if isinstance(msg, list):
                    msg = '; '.join(str(m) for m in msg)
                code = str(d.get('code') or '')
                raise GHLError(_ghl_friendly(r.status_code, msg, code), r.status_code, code)
            return d if isinstance(d, dict) else {'data': d}
        raise last or GHLError('HighLevel did not respond')

    def first(self, variants):
        """Try request shapes in order (classic API first, then v3). Only a 'bad request' moves on to the next shape."""
        last = None
        for i, v in enumerate(variants):
            try:
                return i, self.call(*v)
            except GHLError as e:
                if e.status not in (400, 404, 422):
                    raise
                last = e
        raise last

    # ---- readers ----
    def location(self):
        d = self.call('GET', f'/locations/{self.loc}')
        return d.get('location') if isinstance(d.get('location'), dict) else d

    def custom_fields(self):
        d = self.call('GET', f'/locations/{self.loc}/customFields', {'model': 'contact'})
        return [f for f in (d.get('customFields') or []) if isinstance(f, dict) and (f.get('model') or 'contact') == 'contact']

    def tags(self):
        return [t for t in (self.call('GET', f'/locations/{self.loc}/tags').get('tags') or []) if isinstance(t, dict)]

    def contacts_count(self):
        d = self.call('POST', '/contacts/search', body={'locationId': self.loc, 'pageLimit': 1, 'page': 1})
        return int(d.get('total') or len(d.get('contacts') or []))

    def contacts(self):
        """Yields (rows, total). Cursor paging (searchAfter) so it works past 10,000 contacts."""
        after, page, seen = None, 1, set()
        while True:
            body = {'locationId': self.loc, 'pageLimit': GHL_PAGE}
            if after:
                body['searchAfter'] = after
            else:
                body['page'] = page
            d = self.call('POST', '/contacts/search', body=body)
            rows = [r for r in (d.get('contacts') or []) if isinstance(r, dict) and r.get('id')]
            new = [r for r in rows if r['id'] not in seen]
            if not new:
                return
            seen.update(r['id'] for r in new)
            yield new, d.get('total')
            if len(rows) < GHL_PAGE:
                return
            after = rows[-1].get('searchAfter') or None
            if not after:
                page += 1
                if page * GHL_PAGE > 10000:
                    return

    def pipelines(self):
        return [p for p in (self.call('GET', '/opportunities/pipelines', {'locationId': self.loc}).get('pipelines') or []) if isinstance(p, dict)]

    def _opp_variants(self, extra):
        return [('GET', '/opportunities/search', dict({'location_id': self.loc}, **extra), None, GHL_V2),
                ('GET', '/opportunities/search', dict({'locationId': self.loc}, **extra), None, GHL_V3)]

    def opportunities_count(self):
        _, d = self.first(self._opp_variants({'limit': 1}))
        meta = d.get('meta') if isinstance(d.get('meta'), dict) else {}
        return int(meta.get('total') or d.get('total') or len(d.get('opportunities') or []))

    def opportunities(self):
        extra, seen, page, shape = {'limit': GHL_PAGE}, set(), 1, None
        while True:
            variants = self._opp_variants(extra)
            if shape is None:
                shape, d = self.first(variants)
            else:
                d = self.call(*variants[shape])
            rows = [r for r in (d.get('opportunities') or []) if isinstance(r, dict) and r.get('id')]
            new = [r for r in rows if r['id'] not in seen]
            if not new:
                return
            seen.update(r['id'] for r in new)
            yield new
            if len(rows) < GHL_PAGE:
                return
            meta = d.get('meta') if isinstance(d.get('meta'), dict) else {}
            if meta.get('startAfterId') and meta.get('startAfter'):
                extra = {'limit': GHL_PAGE, 'startAfter': meta['startAfter'], 'startAfterId': meta['startAfterId']}
            else:
                page += 1
                if page * GHL_PAGE > 10000:
                    return
                extra = {'limit': GHL_PAGE, 'page': page}

    def calendars(self):
        return [x for x in (self.call('GET', '/calendars/', {'locationId': self.loc}).get('calendars') or []) if isinstance(x, dict)]

    def links(self):
        return [x for x in (self.call('GET', '/links/', {'locationId': self.loc}).get('links') or []) if isinstance(x, dict)]

    def templates(self):
        out, skip = [], 0
        while skip < 2000:
            d = self.call('GET', f'/locations/{self.loc}/templates', {'originId': self.loc, 'type': 'sms', 'limit': '100', 'skip': str(skip)})
            rows = [x for x in (d.get('templates') or []) if isinstance(x, dict)]
            out += rows
            if len(rows) < 100:
                break
            skip += 100
        return out

    def workflows(self):
        return [x for x in (self.call('GET', '/workflows/', {'locationId': self.loc}).get('workflows') or []) if isinstance(x, dict) and x.get('id')]

    def workflow_definition(self, wid):
        d = self.call('GET', f'/workflows/{wid}/definition', {'locationId': self.loc}, version=GHL_V3)
        return d.get('definition') if isinstance(d.get('definition'), dict) else None

    def phone_numbers(self):
        path = f'/phone-system/numbers/location/{self.loc}'
        _, d = self.first([('GET', path, {'pageSize': 200}, None, GHL_V3), ('GET', path, None, None, GHL_V2)])
        data = d.get('data') if isinstance(d.get('data'), dict) else d
        lc = data.get('isUnderLc', data.get('isUnderGhl'))
        nums = []
        for n in data.get('numbers') or []:
            if not isinstance(n, dict) or not n.get('phoneNumber'):
                continue
            cap = n.get('capabilities') if isinstance(n.get('capabilities'), dict) else {}
            nums.append({'phone': str(n['phoneNumber'])[:20], 'name': str(n.get('friendlyName') or '')[:80], 'type': str(n.get('type') or '')[:20],
                         'sms': bool(cap.get('sms', True)), 'voice': bool(cap.get('voice', True)), 'default': bool(n.get('isDefaultNumber'))})
        return {'numbers': nums, 'lc': None if lc is None else bool(lc)}

    def notes(self, contact_id):
        return [x for x in (self.call('GET', f'/contacts/{contact_id}/notes').get('notes') or []) if isinstance(x, dict)]

    def conversations(self):
        after, seen = None, set()
        while True:
            params = {'locationId': self.loc, 'limit': GHL_PAGE, 'sort': 'desc', 'sortBy': 'last_message_date'}
            if after is not None:
                params['startAfterDate'] = after
            d = self.call('GET', '/conversations/search', params)
            rows = [r for r in (d.get('conversations') or []) if isinstance(r, dict) and r.get('id')]
            new = [r for r in rows if r['id'] not in seen]
            if not new:
                return
            seen.update(r['id'] for r in new)
            yield new, d.get('total')
            if len(rows) < GHL_PAGE:
                return
            srt = rows[-1].get('sort')
            after = srt[0] if isinstance(srt, list) and srt else rows[-1].get('lastMessageDate')
            if after is None:
                return

    def messages(self, conversation_id, cap=300):
        out, last = [], None
        while len(out) < cap:
            params = {'limit': 100}
            if last:
                params['lastMessageId'] = last
            d = self.call('GET', f'/conversations/{conversation_id}/messages', params)
            box = d.get('messages') if isinstance(d.get('messages'), dict) else d
            rows = [m for m in (box.get('messages') or []) if isinstance(m, dict)]
            out += rows
            if not rows or not box.get('nextPage') or not box.get('lastMessageId') or box.get('lastMessageId') == last:
                break
            last = box['lastMessageId']
        return out[:cap]


def _ghl_dt(v):
    """HighLevel timestamp (ISO text or epoch milliseconds) -> our ISO text, or ''."""
    if v in (None, ''):
        return ''
    try:
        if isinstance(v, (int, float)) or str(v).strip().isdigit():
            n = float(v)
            return to_iso(datetime.fromtimestamp(n / 1000 if n > 1e11 else n, timezone.utc))
        dt = parse_iso(v)
        return to_iso(dt) if dt else ''
    except (ValueError, OverflowError, OSError):
        return ''


GHL_CF_TYPES = {'TEXT': 'text', 'LARGE_TEXT': 'textarea', 'RICH_TEXT': 'textarea', 'NUMERICAL': 'number', 'FLOAT': 'number', 'MONETORY': 'number', 'MONETARY': 'number',
                'PHONE': 'phone', 'DATE': 'date', 'SINGLE_OPTIONS': 'dropdown', 'RADIO': 'dropdown', 'URL': 'url', 'EMAIL': 'email'}


def _ghl_options(v):
    out = []
    for o in v if isinstance(v, list) else []:
        if isinstance(o, dict):
            o = o.get('label') or o.get('name') or o.get('value') or o.get('key') or ''
        o = str(o).strip()
        if o and o not in out:
            out.append(o[:200])
    return out[:200]


def _ghl_cf_value(v):
    if isinstance(v, list):
        return ', '.join(_ghl_cf_value(x) for x in v if x not in (None, ''))
    if isinstance(v, dict):
        for k in ('url', 'value', 'label', 'name'):
            if v.get(k):
                return str(v[k])
        urls = [str(x.get('url')) for x in v.values() if isinstance(x, dict) and x.get('url')]
        return ', '.join(urls) if urls else ''
    if isinstance(v, bool):
        return 'true' if v else ''
    return '' if v is None else str(v)


def _ghl_dnd_flags(ct):
    """(sms_dnd, email_dnd). Opt-outs must survive the move, so anything marked DND in HighLevel stays DND here."""
    sms = email = bool(ct.get('dnd'))
    ds = ct.get('dndSettings') if isinstance(ct.get('dndSettings'), dict) else {}
    for ch, val in ds.items():
        on = isinstance(val, dict) and str(val.get('status') or '').lower() in ('active', 'permanent')
        if on and str(ch).lower() == 'sms':
            sms = True
        if on and str(ch).lower() == 'email':
            email = True
    return sms, email


def _ghl_merge(text, link_map=None):
    """HighLevel merge fields already look like ours; only trigger links (keyed by HighLevel's id) need renaming."""
    text = str(text or '')
    for old, slug in (link_map or {}).items():
        text = re.sub(r'\{\{\s*' + re.escape(old) + r'\s*\}\}', '{{trigger_link.%s}}' % slug, text)
    return text


def _ghl_text(html_text):
    s = str(html_text or '')
    if '<' not in s:
        return s.strip()
    s = re.sub(r'(?is)<(script|style)[^>]*>.*?</\1>', '', s)
    s = re.sub(r'(?i)<br\s*/?>|</p>|</div>|</li>|</h[1-6]>', '\n', s)
    s = re.sub(r'(?is)<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', lambda m: m.group(2) if m.group(1) in m.group(2) else f'{m.group(2)} ({m.group(1)})', s)
    s = _html.unescape(re.sub(r'<[^>]+>', '', s))
    return re.sub(r'\n{3,}', '\n\n', re.sub(r'[ \t]+\n', '\n', s)).strip()


def _ghl_find(attrs, keys):
    """First non-empty text value stored under any of `keys`, searching nested objects too."""
    if not isinstance(attrs, dict):
        return ''
    for k in keys:
        v = attrs.get(k)
        if isinstance(v, (str, int, float)) and not isinstance(v, bool) and str(v).strip():
            return str(v)
    for v in attrs.values():
        if isinstance(v, dict):
            r = _ghl_find(v, keys)
            if r:
                return r
    return ''


GHL_UNITS = {'minute': 1, 'min': 1, 'hour': 60, 'hr': 60, 'day': 1440, 'week': 10080, 'month': 43200}


def _ghl_wait_minutes(attrs):
    """Best-effort read of a wait step: looks for a number next to a unit anywhere in the step's settings."""
    def unit_of(u):
        u = str(u or '').lower().rstrip('s')
        return GHL_UNITS.get(u)

    def walk(o):
        if isinstance(o, dict):
            val = next((o[k] for k in ('value', 'amount', 'duration', 'when', 'count') if isinstance(o.get(k), (int, float, str)) and not isinstance(o.get(k), bool)), None)
            unit = next((unit_of(o[k]) for k in ('type', 'unit', 'units', 'timeUnit', 'durationType') if unit_of(o.get(k))), None)
            if val is not None and unit:
                try:
                    n = float(val)
                    if n > 0:
                        return n * unit
                except (TypeError, ValueError):
                    pass
            for v in o.values():
                r = walk(v)
                if r:
                    return r
        elif isinstance(o, list):
            for v in o:
                r = walk(v)
                if r:
                    return r
        return None
    return walk(attrs)


GHL_TRIGGER_MAP = [('trigger_link', 'trigger_link_clicked'), ('tag', 'tag_added'), ('form', 'form_submitted'), ('survey', 'form_submitted'), ('reply', 'customer_replied'),
                   ('replied', 'customer_replied'), ('appointment_status', 'appointment_status_changed'), ('appointment', 'appointment_booked'),
                   ('stage', 'opportunity_stage_changed'), ('opportunity_status', 'opportunity_status_changed'), ('opportunity_created', 'opportunity_created'),
                   ('missed_call', 'missed_call'), ('call_status', 'missed_call'), ('contact_created', 'contact_created')]


def ghl_convert_workflow(defn, link_map=None):
    """Translate a HighLevel workflow definition into our linear steps. Returns (trigger_type, steps, notes).

    Best effort: anything we can't express is listed in `notes` so the user knows what to finish by hand."""
    notes = []
    triggers = [t for t in (defn.get('triggers') or []) if isinstance(t, dict)]
    trigger_type = 'manual'
    if triggers:
        tkey = str(triggers[0].get('type') or '').lower()
        trigger_type = next((ours for needle, ours in GHL_TRIGGER_MAP if needle in tkey), 'manual')
        tname = triggers[0].get('name') or triggers[0].get('type') or 'trigger'
        if trigger_type == 'manual':
            notes.append(f'Trigger "{tname}" has no match here yet — pick a trigger')
        else:
            notes.append(f'Trigger "{tname}" was matched to "{WORKFLOW_TRIGGERS[trigger_type]}" — check its filters')
        if len(triggers) > 1:
            notes.append(f'{len(triggers) - 1} more trigger(s) were not copied (one trigger per workflow here)')
    actions = {str(a.get('id')): a for a in (defn.get('actions') or []) if isinstance(a, dict) and a.get('id')}
    edges = [e for e in (defn.get('edges') or []) if isinstance(e, dict) and not e.get('goto') and str(e.get('from')) in actions and str(e.get('to')) in actions]
    order = []
    if edges:
        nxt, incoming = {}, set()
        for e in edges:
            nxt.setdefault(str(e['from']), []).append(str(e['to']))
            incoming.add(str(e['to']))
        cur = next((i for i in actions if i not in incoming), None)
        while cur and cur not in order:
            order.append(cur)
            outs = nxt.get(cur) or []
            if len(set(outs)) > 1:
                notes.append(f'"{actions[cur].get("name") or actions[cur].get("type")}" splits into branches — the steps after it were not copied')
                break
            cur = outs[0] if outs else None
    else:
        order = list(actions)
    steps = []
    for aid in order:
        a = actions[aid]
        t = str(a.get('type') or '').lower()
        label = a.get('name') or a.get('type') or 'step'
        at = a.get('attributes') if isinstance(a.get('attributes'), dict) else {}
        step = None
        if 'wait' in t or 'delay' in t:
            mins = _ghl_wait_minutes(at)
            if not mins:
                mins = 1440
                notes.append(f'Wait "{label}": could not read the length — set to 1 day, please check')
            step = {'action': 'wait', 'config': {'minutes': round(mins, 2)}}
        elif 'tag' in t and ('add' in t or 'remove' in t):
            raw = at.get('tags') if isinstance(at.get('tags'), list) else [_ghl_find(at, ('tag', 'tags', 'name'))]
            tags = ', '.join(_ghl_options(raw))
            if tags:
                step = {'action': 'remove_tag' if 'remove' in t else 'add_tag', 'config': {'tag': tags}}
        elif 'webhook' in t:
            url = _ghl_find(at, ('url', 'webhookUrl', 'endpoint'))
            if re.match(r'^https?://', url):
                step = {'action': 'webhook', 'config': {'url': url[:2000]}}
        elif 'dnd' in t:
            step = {'action': 'set_dnd', 'config': {'dnd': 1}}
        elif 'note' in t:
            body = _ghl_text(_ghl_find(at, ('body', 'note', 'text', 'message')))
            if body:
                step = {'action': 'add_note', 'config': {'body': _ghl_merge(body, link_map)[:5000]}}
        elif 'task' in t:
            step = {'action': 'create_task', 'config': {'title': _ghl_merge(_ghl_find(at, ('title', 'name', 'body')) or str(label), link_map)[:200], 'due_in_days': 1}}
        elif 'notification' in t or 'internal' in t:
            body = _ghl_text(_ghl_find(at, ('body', 'message', 'html', 'text')))
            if body:
                step = {'action': 'internal_notify', 'config': {'subject': _ghl_merge(_ghl_find(at, ('subject', 'title')) or str(label), link_map)[:300], 'body': _ghl_merge(body, link_map)[:10000], 'to': ''}}
        elif 'sms' in t and 'review' not in t:
            body = _ghl_find(at, ('body', 'message', 'text', 'sms', 'content'))
            if body.strip():
                step = {'action': 'send_sms', 'config': {'message': _ghl_merge(_ghl_text(body), link_map)[:1600]}}
        elif 'email' in t:
            body = _ghl_text(_ghl_find(at, ('html', 'body', 'message', 'content', 'text')))
            if body:
                step = {'action': 'send_email', 'config': {'subject': _ghl_merge(_ghl_find(at, ('subject', 'title')) or str(label), link_map)[:300], 'body': _ghl_merge(body, link_map)[:20000]}}
                notes.append(f'Email "{label}" was copied as plain text — check the wording and links')
        if step:
            steps.append(step)
        else:
            notes.append(f'Step "{label}" ({a.get("type")}) was not copied — add it by hand')
    return trigger_type, steps, notes


def ghl_job_dict(row):
    d = dict(row)
    for k, default in (('options', {}), ('progress', {}), ('report', {})):
        d[k] = jloads(d.get(k), default)
    return d


def _ghl_clean_ids(d):
    token = re.sub(r'^bearer\s+', '', str(d.get('token') or '').strip(), flags=re.I)
    loc = str(d.get('location_id') or '').strip()
    if len(token) < 20 or re.search(r'\s', token) or len(token) > 2000:
        raise ValueError('Paste the full Private Integration token from HighLevel')
    if not re.match(r'^[A-Za-z0-9_-]{8,64}$', loc):
        raise ValueError('The Location ID looks wrong — copy it from HighLevel → Settings → Business Profile')
    return token, loc


@app.post('/api/ghl/preview')
@require_auth
def ghl_preview():
    """Checks the token and counts what can be imported. Reads only; changes nothing."""
    try:
        token, loc = _ghl_clean_ids(req_json())
    except ValueError as e:
        return err(str(e))
    cl = GHLClient(token, loc)
    sections, auth_fail, tried = {}, 0, 0

    def probe(key, fn):
        nonlocal auth_fail, tried
        tried += 1
        try:
            sections[key] = {'ok': True, 'count': fn()}
        except GHLError as e:
            auth_fail += e.status in (401, 403)
            sections[key] = {'ok': False, 'count': 0, 'error': str(e), 'code': e.code}
        except Exception as e:
            traceback.print_exc()
            sections[key] = {'ok': False, 'count': 0, 'error': 'Unexpected reply from HighLevel'}

    location = {}

    def read_location():
        nonlocal location
        lo = cl.location()
        location = {'name': str(lo.get('name') or '')[:200], 'timezone': str(lo.get('timezone') or '')[:60]}
        return 1
    probe('profile', read_location)
    probe('custom_fields', lambda: len(cl.custom_fields()))
    probe('tags', lambda: len(cl.tags()))
    probe('contacts', cl.contacts_count)
    pipes = []

    def read_pipes():
        nonlocal pipes
        pipes = cl.pipelines()
        return len(pipes)
    probe('pipelines', read_pipes)
    if sections['pipelines']['ok']:
        try:
            sections['pipelines']['opportunities'] = cl.opportunities_count()
        except GHLError:
            sections['pipelines']['opportunities'] = None
    probe('calendars', lambda: len(cl.calendars()))
    probe('links', lambda: len(cl.links()))
    probe('templates', lambda: len(cl.templates()))
    wfs = []

    def read_wfs():
        nonlocal wfs
        wfs = cl.workflows()
        return len(wfs)
    probe('workflows', read_wfs)
    if sections['workflows']['ok'] and wfs:
        try:
            cl.workflow_definition(wfs[0]['id'])
            sections['workflows']['full_export'] = True
        except GHLError:
            sections['workflows']['full_export'] = False
    phone = {'numbers': [], 'lc': None}
    try:
        phone = cl.phone_numbers()
    except GHLError as e:
        phone['error'] = str(e)
    except Exception:
        phone['error'] = 'Unexpected reply from HighLevel'
    if auth_fail == tried:
        return err('HighLevel refused that token. Check that you copied the whole token, that it was created inside this sub-account, and that the Location ID matches.')
    for key in ('notes', 'messages'):
        sections[key] = {'ok': sections['contacts']['ok'], 'count': None}
    return jsonify({'location': location, 'location_id': loc, 'sections': sections, 'phone': phone,
                    'labels': dict(GHL_SECTIONS), 'order': GHL_SECTION_KEYS})


@app.post('/api/ghl/import')
@require_auth
def ghl_import_start():
    d = req_json()
    try:
        token, loc = _ghl_clean_ids(d)
    except ValueError as e:
        return err(str(e))
    chosen = [k for k in GHL_SECTION_KEYS if k in (d.get('sections') or [])]
    if not chosen:
        return err('Pick at least one thing to import')
    aid = g.account['id']
    job_id = secrets.token_hex(8)
    with _ghl_lock:
        if aid in _ghl_running:
            return err('An import from HighLevel is already running for this account', 409)
        _ghl_running[aid] = job_id
    opts = {'sections': chosen, 'duplicate_mode': 'skip' if d.get('duplicate_mode') == 'skip' else 'update',
            'workflow_drafts': d.get('workflow_drafts') is not False}
    c = db()
    try:
        c.execute('INSERT INTO ghl_imports(id, account_id, user_email, location_id, location_name, options, status, progress, report, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                  (job_id, aid, g.user['email'] if getattr(g, 'user', None) else 'API', loc, str(d.get('location_name') or '')[:200], json.dumps(opts), 'running',
                   json.dumps({k: {'status': 'pending'} for k in chosen}), '{}', now_iso()))
        c.commit()
    except Exception:
        with _ghl_lock:
            _ghl_running.pop(aid, None)
        raise
    finally:
        c.close()
    threading.Thread(target=run_ghl_import, args=(job_id, token), daemon=True, name='ghl-import').start()
    return jsonify({'id': job_id}), 201


@app.get('/api/ghl/imports')
@require_auth
def ghl_import_list():
    c = db()
    rows = c.execute('SELECT * FROM ghl_imports WHERE account_id=? ORDER BY created_at DESC LIMIT 10', (g.account['id'],)).fetchall()
    c.close()
    return jsonify({'imports': [ghl_job_dict(r) for r in rows], 'labels': dict(GHL_SECTIONS)})


@app.get('/api/ghl/imports/<job_id>')
@require_auth
def ghl_import_get(job_id):
    c = db()
    row = c.execute('SELECT * FROM ghl_imports WHERE id=? AND account_id=?', (job_id, g.account['id'])).fetchone()
    c.close()
    if not row:
        return err('Not found', 404)
    return jsonify({'import': ghl_job_dict(row), 'labels': dict(GHL_SECTIONS)})


def run_ghl_import(job_id, token):
    """Background import. Safe to run twice: everything is matched by HighLevel id / phone / email / name first."""
    c = db()
    job = c.execute('SELECT * FROM ghl_imports WHERE id=?', (job_id,)).fetchone()
    aid, loc = job['account_id'], job['location_id']
    opts = jloads(job['options'], {})
    chosen = opts.get('sections') or []
    mode = opts.get('duplicate_mode', 'update')
    cl = GHLClient(token, loc)
    progress = jloads(job['progress'], {})
    report = {'warnings': [], 'workflows': [], 'links': [], 'phone': None}
    contact_map, link_map, cf_map = {}, {}, {}
    last_save = [0.0]

    def save(force=False):
        if force or time.time() - last_save[0] > 1.5:
            c.execute('UPDATE ghl_imports SET progress=?, report=? WHERE id=?', (json.dumps(progress), json.dumps(report), job_id))
            c.commit()
            last_save[0] = time.time()

    def warn(msg):
        if len(report['warnings']) < 200:
            report['warnings'].append(str(msg)[:300])

    def local_contact(ghl_id):
        if not ghl_id:
            return None
        if ghl_id in contact_map:
            return contact_map[ghl_id]
        r = c.execute('SELECT id FROM contacts WHERE account_id=? AND external_id=? LIMIT 1', (aid, 'ghl:' + str(ghl_id))).fetchone()
        if r:
            contact_map[ghl_id] = r['id']
        return r['id'] if r else None

    def section(key, fn):
        if key not in chosen:
            return
        p = progress[key] = {'status': 'running', 'done': 0, 'total': None, 'created': 0, 'updated': 0, 'skipped': 0}
        save(True)
        try:
            fn(p)
            p['status'] = 'done'
        except GHLError as e:
            c.commit()
            p['status'], p['error'] = 'error', str(e)
        except Exception as e:
            traceback.print_exc()
            c.rollback()
            p['status'], p['error'] = 'error', f'Stopped unexpectedly ({e.__class__.__name__})'
        c.commit()
        save(True)

    # ---- sections ----
    def do_profile(p):
        lo = cl.location()
        acct = c.execute('SELECT * FROM accounts WHERE id=?', (aid,)).fetchone()
        biz = lo.get('business') if isinstance(lo.get('business'), dict) else {}
        addr = ', '.join(str(x).strip() for x in (lo.get('address') or biz.get('address'), lo.get('city') or biz.get('city'), lo.get('state') or biz.get('state'),
                                                     lo.get('postalCode') or biz.get('postalCode')) if x and str(x).strip())
        phone = normalize_phone(str(lo.get('phone') or '')) or ''
        email = str(lo.get('email') or '').strip().lower()
        want = {'business_email': email if EMAIL_RE.match(email) else '', 'business_phone': phone, 'business_address': addr[:300],
                'business_website': str(lo.get('website') or biz.get('website') or '').strip()[:300]}
        sets = {k: v for k, v in want.items() if v and not (acct[k] or '').strip()}
        if sets:
            c.execute(f"UPDATE accounts SET {','.join(k + '=?' for k in sets)} WHERE id=?", list(sets.values()) + [aid])
        if lo.get('name') and not job['location_name']:
            c.execute('UPDATE ghl_imports SET location_name=? WHERE id=?', (str(lo['name'])[:200], job_id))
        p['done'] = p['total'] = 1
        p['updated'] = len(sets)

    def load_cf_map(create, p=None):
        fields = cl.custom_fields()
        defs = {r['label'].strip().lower(): r for r in get_cf_defs(c, aid)}
        if p is not None:
            p['total'] = len(fields)
        for f in fields:
            label = str(f.get('name') or '').strip()
            if not label or not f.get('id'):
                continue
            kind = str(f.get('dataType') or 'TEXT').upper()
            row = defs.get(label.lower())
            if row:
                cf_map[f['id']] = row['field_key']
                if p is not None:
                    p['skipped'] += 1
            elif create:
                key = create_cf_def(c, aid, label, GHL_CF_TYPES.get(kind, 'text'), _ghl_options(f.get('picklistOptions')) if GHL_CF_TYPES.get(kind) == 'dropdown' else None)
                cf_map[f['id']] = key
                defs[label.lower()] = {'field_key': key, 'label': label}
                if p is not None:
                    p['created'] += 1
            if p is not None:
                p['done'] += 1

    def do_custom_fields(p):
        load_cf_map(True, p)

    def do_tags(p):
        tags = cl.tags()
        p['total'] = len(tags)
        for t in tags:
            name = str(t.get('name') or '').strip()
            if name:
                existed = c.execute('SELECT 1 FROM tags WHERE account_id=? AND lower(name)=lower(?)', (aid, name)).fetchone()
                get_or_create_tag(c, aid, name)
                p['skipped' if existed else 'created'] += 1
            p['done'] += 1

    def do_contacts(p):
        if not cf_map:
            try:
                load_cf_map('custom_fields' in chosen)
            except GHLError as e:
                warn(f'Custom field values were skipped: {e}')
        for rows, total in cl.contacts():
            if total:
                p['total'] = int(total)
            for ct in rows:
                p['done'] += 1
                vals = {'first_name': ct.get('firstName') or ct.get('firstNameRaw'), 'last_name': ct.get('lastName') or ct.get('lastNameRaw'),
                        'phone': ct.get('phone'), 'email': ct.get('email'), 'company_name': ct.get('companyName'), 'address1': ct.get('address1') or ct.get('address'),
                        'city': ct.get('city'), 'state': ct.get('state'), 'postal_code': ct.get('postalCode'), 'country': ct.get('country'), 'website': ct.get('website'),
                        'date_of_birth': str(ct.get('dateOfBirth') or '')[:10], 'timezone': ct.get('timezone'), 'source': ct.get('source')}
                if not (vals['first_name'] or vals['last_name']):
                    vals['name'] = ct.get('contactName') or ct.get('name')
                cols, _ = contact_columns({k: v for k, v in vals.items() if v not in (None, '')}, strict=False)
                ext = 'ghl:' + str(ct['id'])
                existing = c.execute('SELECT * FROM contacts WHERE account_id=? AND external_id=? LIMIT 1', (aid, ext)).fetchone()
                if not existing and not cols.get('phone') and not cols.get('email'):
                    p['skipped'] += 1
                    continue
                existing = existing or find_duplicate(c, aid, cols.get('phone'), cols.get('email'))
                raw = {}
                for cf in ct.get('customFields') or []:
                    if isinstance(cf, dict) and cf.get('id') in cf_map:
                        v = _ghl_cf_value(cf.get('value', cf.get('fieldValue')))
                        if v != '':
                            raw[cf_map[cf['id']]] = v
                custom = clean_custom_values(c, aid, raw)
                sms_dnd, email_dnd = _ghl_dnd_flags(ct)
                if existing:
                    cid = existing['id']
                    contact_map[ct['id']] = cid
                    if mode == 'skip':
                        if not existing['external_id']:
                            c.execute('UPDATE contacts SET external_id=? WHERE id=?', (ext, cid))
                        p['skipped'] += 1
                    else:
                        update_contact_row(c, existing, cols, custom, only_fill=True)
                        c.execute('UPDATE contacts SET external_id=? WHERE id=?', (ext, cid))
                        p['updated'] += 1
                else:
                    cols['source'] = cols.get('source') or 'HighLevel'
                    cid = insert_contact(c, aid, cols, custom)
                    contact_map[ct['id']] = cid
                    added = _ghl_dt(ct.get('dateAdded'))
                    c.execute('UPDATE contacts SET external_id=?, created_at=COALESCE(NULLIF(?, \'\'), created_at) WHERE id=?', (ext, added, cid))
                    log_activity(c, cid, aid, 'created', 'Imported from HighLevel')
                    p['created'] += 1
                # Opt-outs always carry over, even in "skip" mode: texting someone who unsubscribed is the one mistake that matters.
                if sms_dnd:
                    c.execute('UPDATE contacts SET dnd=1 WHERE id=? AND dnd=0', (cid,))
                if email_dnd:
                    c.execute('UPDATE contacts SET email_dnd=1 WHERE id=? AND email_dnd=0', (cid,))
                tags = [str(t) for t in (ct.get('tags') or []) if t]
                if tags and not (existing and mode == 'skip'):
                    for name in split_tags(tags):
                        c.execute('INSERT OR IGNORE INTO contact_tags(contact_id, tag_id) VALUES (?, ?)', (cid, get_or_create_tag(c, aid, name)))
                    sync_tag_text(c, aid, [cid])
            c.commit()
            save()
        if p['total'] is None:
            p['total'] = p['done']

    def do_pipelines(p):
        stage_map, pipe_map = {}, {}
        for gp in cl.pipelines():
            name = str(gp.get('name') or '').strip()[:100]
            if not name or not gp.get('id'):
                continue
            stages = sorted([s for s in (gp.get('stages') or []) if isinstance(s, dict) and s.get('name')], key=lambda s: s.get('position') or 0)
            row = c.execute('SELECT id FROM pipelines WHERE account_id=? AND lower(name)=lower(?) ORDER BY id LIMIT 1', (aid, name)).fetchone()
            pid = row['id'] if row else create_pipeline(c, aid, name, [str(s['name']).strip()[:100] for s in stages] or DEFAULT_STAGES)
            pipe_map[gp['id']] = pid
            ours = {r['name'].strip().lower(): r['id'] for r in c.execute('SELECT id, name FROM pipeline_stages WHERE pipeline_id=?', (pid,))}
            for s in stages:
                sname = str(s['name']).strip()[:100]
                if sname.lower() not in ours:
                    pos = c.execute('SELECT COALESCE(MAX(position),0)+1 FROM pipeline_stages WHERE pipeline_id=?', (pid,)).fetchone()[0]
                    ours[sname.lower()] = c.execute('INSERT INTO pipeline_stages(pipeline_id, account_id, name, position, created_at) VALUES (?, ?, ?, ?, ?)',
                                                    (pid, aid, sname, pos, now_iso())).lastrowid
                stage_map[s.get('id')] = ours[sname.lower()]
        p['pipelines'] = len(pipe_map)
        c.commit()
        no_contact = 0
        for rows in cl.opportunities():
            for o in rows:
                p['done'] += 1
                pid = pipe_map.get(o.get('pipelineId'))
                if not pid:
                    p['skipped'] += 1
                    continue
                sid = stage_map.get(o.get('pipelineStageId')) or c.execute('SELECT id FROM pipeline_stages WHERE pipeline_id=? ORDER BY position, id LIMIT 1', (pid,)).fetchone()['id']
                oc = o.get('contact') if isinstance(o.get('contact'), dict) else {}
                cid = local_contact(o.get('contactId') or oc.get('id'))
                if not cid:
                    dup = find_duplicate(c, aid, normalize_phone(str(oc.get('phone') or '')) or '', str(oc.get('email') or '').strip().lower())
                    cid = dup['id'] if dup else None
                if not cid:
                    no_contact += 1
                    p['skipped'] += 1
                    continue
                status = str(o.get('status') or 'open').lower()
                status = status if status in OPP_STATUSES else 'open'
                try:
                    value = float(o.get('monetaryValue') or 0)
                except (TypeError, ValueError):
                    value = 0
                ext = 'ghl:' + str(o['id'])
                name = str(o.get('name') or oc.get('name') or 'Opportunity').strip()[:200]
                row = c.execute('SELECT id FROM opportunities WHERE account_id=? AND external_id=? LIMIT 1', (aid, ext)).fetchone()
                now = now_iso()
                if row:
                    if mode == 'skip':
                        p['skipped'] += 1
                    else:
                        c.execute('UPDATE opportunities SET pipeline_id=?, stage_id=?, name=?, value=?, status=?, updated_at=? WHERE id=?', (pid, sid, name, value, status, now, row['id']))
                        p['updated'] += 1
                else:
                    created = _ghl_dt(o.get('createdAt')) or now
                    c.execute('INSERT INTO opportunities(account_id, pipeline_id, stage_id, contact_id, name, value, status, source, created_at, updated_at, stage_changed_at, external_id) '
                              'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                              (aid, pid, sid, cid, name, value, status, str(o.get('source') or 'HighLevel')[:100], created, now, _ghl_dt(o.get('lastStageChangeAt')) or created, ext))
                    p['created'] += 1
            c.commit()
            save()
        p['total'] = p['done']
        if no_contact:
            warn(f'{no_contact} opportunit{"y" if no_contact == 1 else "ies"} skipped because the contact was not imported. Tick Contacts and run again.')

    def do_calendars(p):
        cals = cl.calendars()
        p['total'] = len(cals)
        acct = c.execute('SELECT * FROM accounts WHERE id=?', (aid,)).fetchone()
        for gc in cals:
            p['done'] += 1
            name = str(gc.get('name') or '').strip()[:100]
            if not name:
                continue
            if c.execute('SELECT 1 FROM calendars WHERE account_id=? AND lower(name)=lower(?)', (aid, name)).fetchone():
                p['skipped'] += 1
                continue
            try:
                dur = float(gc.get('slotDuration') or 30) * (60 if str(gc.get('slotDurationUnit') or '').lower().startswith('hour') else 1)
            except (TypeError, ValueError):
                dur = 30
            dur = int(min(max(dur, 5), 480))
            v = {'account_id': aid, 'name': name, 'slug': unique_slug(c, f"{acct['name']}-{name}"), 'description': _ghl_text(gc.get('description'))[:2000], 'duration': dur,
                 'slot_interval': dur, 'availability': json.dumps(DEFAULT_AVAILABILITY), 'timezone': acct['timezone'] or 'America/New_York', 'created_at': now_iso(),
                 'confirmation_sms': "Hi {{contact.first_name|there}}, you're booked with {{location.name}} for {{appointment.date_time}}. Need to cancel? {{appointment.cancel_link}}"}
            keys = list(v)
            c.execute(f"INSERT INTO calendars({','.join(keys)}) VALUES ({','.join('?' * len(keys))})", [v[k] for k in keys])
            p['created'] += 1
        if p['created']:
            warn('Calendars were created with Monday to Friday, 9 to 5 availability. Set your real hours in Calendars, and share the new booking links.')

    def load_link_map(create, p=None):
        links = cl.links()
        if p is not None:
            p['total'] = len(links)
        for gl in links:
            name, url = str(gl.get('name') or '').strip()[:100], str(gl.get('redirectTo') or '').strip()
            if not name:
                continue
            row = c.execute('SELECT slug FROM trigger_links WHERE account_id=? AND lower(name)=lower(?)', (aid, name)).fetchone()
            slug = row['slug'] if row else None
            if not row and create:
                if not re.match(r'^https?://[^\s]+\.[^\s]+', url):
                    warn(f'Trigger link "{name}" was skipped because its address is not a normal web link')
                    if p is not None:
                        p['skipped'] += 1
                        p['done'] += 1
                    continue
                base = slug = trigger_link_slug(name)
                n = 2
                while c.execute('SELECT 1 FROM trigger_links WHERE account_id=? AND slug=?', (aid, slug)).fetchone():
                    slug = f'{base}_{n}'
                    n += 1
                c.execute('INSERT INTO trigger_links(account_id, name, slug, url, created_at) VALUES (?, ?, ?, ?, ?)', (aid, name, slug, url[:2000], now_iso()))
                report['links'].append({'name': name, 'token': '{{trigger_link.%s}}' % slug})
                if p is not None:
                    p['created'] += 1
            elif p is not None:
                p['skipped'] += 1
            if slug:
                for key in (gl.get('fieldKey'), f"trigger_link.{gl.get('id')}" if gl.get('id') else None):
                    if key:
                        link_map[str(key).strip('{} ')] = slug
            if p is not None:
                p['done'] += 1

    def do_links(p):
        load_link_map(True, p)

    def need_links():
        if not link_map:
            try:
                load_link_map(False)
            except GHLError:
                pass

    def do_templates(p):
        need_links()
        tpls = cl.templates()
        p['total'] = len(tpls)
        for t in tpls:
            p['done'] += 1
            name = str(t.get('name') or '').strip()[:100]
            body = t.get('template') if isinstance(t.get('template'), dict) else {}
            text = _ghl_merge(_ghl_text(body.get('body') or t.get('body')), link_map)[:1600]
            if not name or not text or str(t.get('type') or 'sms').lower() != 'sms':
                p['skipped'] += 1
                continue
            if c.execute('SELECT 1 FROM templates WHERE account_id=? AND lower(name)=lower(?)', (aid, name)).fetchone():
                p['skipped'] += 1
                continue
            c.execute('INSERT INTO templates(account_id, name, body, created_at, updated_at) VALUES (?, ?, ?, ?, ?)', (aid, name, text, now_iso(), now_iso()))
            p['created'] += 1

    def do_workflows(p):
        need_links()
        wfs = cl.workflows()
        p['total'] = len(wfs)
        export_ok = True
        for w in wfs:
            p['done'] += 1
            name = str(w.get('name') or '').strip()[:200] or 'Untitled workflow'
            item = {'name': name, 'ghl_status': str(w.get('status') or ''), 'result': 'rebuild', 'steps': 0, 'notes': []}
            if c.execute('SELECT 1 FROM workflows WHERE account_id=? AND lower(name)=lower(?)', (aid, name)).fetchone():
                item['result'] = 'exists'
                p['skipped'] += 1
                report['workflows'].append(item)
                continue
            trigger_type, steps = 'manual', []
            if export_ok:
                try:
                    defn = cl.workflow_definition(w['id'])
                    if defn:
                        trigger_type, steps, item['notes'] = ghl_convert_workflow(defn, link_map)
                        validate_workflow({'trigger_type': trigger_type, 'trigger_config': {}, 'steps': steps})
                        item['result'], item['steps'] = 'converted', len(steps)
                except GHLError as e:
                    if e.status != 404:
                        export_ok = False
                except ValueError as e:
                    trigger_type, steps = 'manual', []
                    item['notes'] = [f'Could not be converted automatically ({e})']
            if item['result'] == 'converted' or opts.get('workflow_drafts', True):
                wid = secrets.token_hex(8)
                c.execute('INSERT INTO workflows(id, account_id, name, trigger_type, trigger_config, steps, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                          (wid, aid, name, trigger_type, '{}', json.dumps(steps), 'draft', now_iso()))
                item['id'] = wid
                p['created'] += 1
            report['workflows'].append(item)
            save()
        p['converted'] = sum(1 for i in report['workflows'] if i['result'] == 'converted')
        p['rebuild'] = sum(1 for i in report['workflows'] if i['result'] == 'rebuild')
        report['workflow_export'] = export_ok and bool(p['converted'])

    def imported_contacts():
        return c.execute("SELECT id, external_id FROM contacts WHERE account_id=? AND external_id LIKE 'ghl:%' ORDER BY id", (aid,)).fetchall()

    def do_notes(p):
        rows = imported_contacts()
        p['total'] = len(rows)
        for r in rows:
            p['done'] += 1
            have = {n['body'] for n in c.execute('SELECT body FROM notes WHERE contact_id=?', (r['id'],))}
            for n in cl.notes(r['external_id'][4:]):
                body = (str(n.get('bodyText') or '') or _ghl_text(n.get('body'))).strip()[:5000]
                if n.get('title'):
                    body = f"{str(n['title']).strip()}\n{body}".strip()[:5000]
                if not body or body in have:
                    continue
                have.add(body)
                c.execute('INSERT INTO notes(contact_id, account_id, body, created_at) VALUES (?, ?, ?, ?)', (r['id'], aid, body, _ghl_dt(n.get('dateAdded')) or now_iso()))
                p['created'] += 1
            if p['done'] % 25 == 0:
                c.commit()
                save()

    def do_messages(p):
        for convs, total in cl.conversations():
            if total:
                p['total'] = int(total)
            for cv in convs:
                p['done'] += 1
                cid = local_contact(cv.get('contactId'))
                if not cid:
                    p['skipped'] += 1
                    continue
                conv = get_or_create_conversation(c, aid, cid)
                have = {m['provider_id'] for m in c.execute("SELECT provider_id FROM messages WHERE conversation_id=? AND provider_id LIKE 'ghl:%'", (conv['id'],))}
                newest = None
                for m in cl.messages(cv['id']):
                    kind = str(m.get('messageType') or '').upper()
                    channel = 'sms' if 'SMS' in kind else 'email' if 'EMAIL' in kind else 'webchat' if 'CHAT' in kind else ''
                    body = _ghl_text(m.get('body'))[:5000]
                    pid = 'ghl:' + str(m.get('id') or '')
                    sent = _ghl_dt(m.get('dateAdded'))
                    if not channel or not body or not m.get('id') or not sent or pid in have:
                        continue
                    have.add(pid)
                    direction = 'inbound' if str(m.get('direction') or '').lower() == 'inbound' else 'outbound'
                    status = 'received' if direction == 'inbound' else ('failed' if str(m.get('status') or '').lower() in ('failed', 'undelivered') else 'delivered')
                    c.execute('INSERT INTO messages(conversation_id, direction, body, sent_at, status, channel, provider_id) VALUES (?, ?, ?, ?, ?, ?, ?)',
                              (conv['id'], direction, body, sent, status, channel, pid))
                    p['created'] += 1
                    if newest is None or sent > newest[0]:
                        newest = (sent, body, direction)
                if newest and (not conv['last_at'] or not conv['last_message'] or newest[0] > conv['last_at']):
                    c.execute('UPDATE conversations SET last_message=?, last_direction=?, last_at=? WHERE id=?', (newest[1][:300], newest[2], newest[0], conv['id']))
            c.commit()
            save()
        if p['total'] is None:
            p['total'] = p['done']

    status, error = 'completed', ''
    try:
        for key, fn in (('profile', do_profile), ('custom_fields', do_custom_fields), ('tags', do_tags), ('contacts', do_contacts), ('pipelines', do_pipelines),
                        ('calendars', do_calendars), ('links', do_links), ('templates', do_templates), ('workflows', do_workflows), ('notes', do_notes), ('messages', do_messages)):
            section(key, fn)
        try:
            report['phone'] = cl.phone_numbers()
        except GHLError as e:
            report['phone'] = {'numbers': [], 'lc': None, 'error': str(e)}
        except Exception:
            report['phone'] = {'numbers': [], 'lc': None, 'error': 'Unexpected reply from HighLevel'}
        failed = [k for k in chosen if progress.get(k, {}).get('status') == 'error']
        if failed and len(failed) == len(chosen):
            status, error = 'failed', progress[failed[0]].get('error', '')
        ct = progress.get('contacts') or {}
        total = sum((progress.get(k) or {}).get('done') or 0 for k in chosen)
        made = sum(((progress.get(k) or {}).get('created') or 0) + ((progress.get(k) or {}).get('updated') or 0) for k in chosen)
        name = c.execute('SELECT location_name FROM ghl_imports WHERE id=?', (job_id,)).fetchone()['location_name'] or loc
        c.execute('INSERT INTO bulk_actions(account_id, user_email, action, label, detail, total, succeeded, skipped, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                  (aid, job['user_email'], 'import', f'Import from HighLevel: {name}'[:300],
                   f"{ct.get('created', 0)} contacts added, {ct.get('updated', 0)} updated" if ct else 'Settings and assets', total, made, max(0, total - made), 'completed', now_iso()))
    except Exception as e:
        traceback.print_exc()
        c.rollback()
        status, error = 'failed', f'Import stopped unexpectedly ({e.__class__.__name__})'
    finally:
        try:
            c.execute('UPDATE ghl_imports SET status=?, error=?, progress=?, report=?, finished_at=? WHERE id=?', (status, error, json.dumps(progress), json.dumps(report), now_iso(), job_id))
            c.commit()
        finally:
            c.close()
            with _ghl_lock:
                if _ghl_running.get(aid) == job_id:
                    del _ghl_running[aid]


_workers_started = False


def start_workers():
    global _workers_started
    if _workers_started:
        return
    _workers_started = True
    threading.Thread(target=workflow_worker, daemon=True, name='workflow-worker').start()
    threading.Thread(target=campaign_worker, daemon=True, name='campaign-worker').start()
    threading.Thread(target=email_reply_worker, daemon=True, name='email-reply-worker').start()


if os.environ.get('KOLDEMAIL_NO_WORKERS') != '1':
    start_workers()

if __name__ == '__main__':
    app.run(host=os.environ.get('HOST', '127.0.0.1'), port=int(os.environ.get('PORT', 5000)), debug=False, threaded=True)
