"""End-to-end API tests. Run: python -m pytest tests/ -q   (or: python tests/test_app.py)

Uses a throwaway SQLite DB and a fake SMS provider; no network access."""
import os
import sys
import io
import json
import time
import tempfile
import sqlite3
import shutil

TMP = tempfile.mkdtemp(prefix='koldemail-test-')
os.environ['DATABASE_URL'] = 'sqlite:///' + os.path.join(TMP, 'test.db').replace('\\', '/')
os.environ['KOLDEMAIL_NO_WORKERS'] = '1'
os.environ['SMTP_HOST'] = ''
os.environ['SECRET_KEY'] = 'test'
os.environ['TWILIO_VALIDATE'] = 'false'
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'app'))

import app as A  # noqa: E402

SENT = []


class FakeSMS:
    def send(self, to, body):
        SENT.append((to, body))
        return True, ''


REAL_GET_SMS_PROVIDER = A.get_sms_provider
A.get_sms_provider = lambda account: FakeSMS()
CODES = {}
_orig_send_email = A.send_email


def fake_email(to, subject, body, **kw):
    import re
    m = re.search(r'code is: (\d{6})', body)
    if m:
        CODES[to] = m.group(1)
    return True


A.send_email = fake_email


def login(client, email):
    _c = A.db(); _c.execute('DELETE FROM login_codes WHERE email=?', (email,)); _c.commit(); _c.close()  # tests reuse users; stay under the 5-codes/15-min limit
    r = client.post('/api/auth/login', json={'email': email})
    assert r.status_code == 200, r.json
    r = client.post('/api/auth/verify', json={'email': email, 'code': CODES[email]})
    assert r.status_code == 200, r.json


def setup_module(_=None):
    pass


def run_workers():
    A.campaign_worker_tick = None
    for _ in range(20):
        c = A.db()
        ids = [r['id'] for r in c.execute("SELECT id FROM campaigns WHERE status='sending'")]
        c.close()
        if not ids:
            break
        for i in ids:
            A.run_campaign_batch(i)


def drain_workflows():
    c = A.db()
    ids = [r['id'] for r in c.execute("SELECT id FROM workflow_enrollments WHERE status='active'")]
    c.close()
    for i in ids:
        A.process_workflow_enrollment(i)


def test_everything():
    client = A.app.test_client()
    # setup + login
    assert client.post('/api/setup', json={'name': 'Kold Biz', 'email': 'owner@example.com'}).status_code == 201
    r = client.post('/api/auth/verify', json={'email': 'owner@example.com', 'code': '000000'})
    assert r.status_code == 401
    login(client, 'owner@example.com')
    me = client.get('/api/me').json
    assert me['name'] == 'Kold Biz' and me['user']['email'] == 'owner@example.com'

    # settings: twilio save (the old dashboard bug) + secret masking
    r = client.patch('/api/settings', json={'twilio_sid': 'AC123', 'twilio_token': 'secrettoken', 'twilio_phone': '(555) 222-3333', 'business_email': 'hi@biz.com'})
    assert r.status_code == 200, r.json
    s = client.get('/api/settings').json
    assert s['twilio_phone'] == '+15552223333' and s['twilio_token_set'] and 'secrettoken' not in json.dumps(s)
    client.patch('/api/settings', json={'twilio_token': ''})  # blank keeps secret
    c = A.db()
    assert c.execute('SELECT twilio_token FROM accounts WHERE id=1').fetchone()[0] == 'secrettoken'
    c.close()
    assert client.patch('/api/settings', json={'timezone': 'Mars/Base'}).status_code == 400

    # custom fields
    r = client.post('/api/custom-fields', json={'label': 'Property Value', 'field_type': 'number'})
    assert r.status_code == 201
    assert r.json['custom_field']['field_key'] == 'property_value'
    client.post('/api/custom-fields', json={'label': 'Lead Status', 'field_type': 'dropdown', 'options': 'New, Hot, Cold'})

    # contacts
    r = client.post('/api/contacts', json={'first_name': 'Jane', 'last_name': 'Doe', 'phone': '555-111-2222', 'email': 'JANE@x.com',
                                           'city': 'Austin', 'state': 'tx', 'tags': 'hot, roofing', 'custom_fields': {'property_value': '$350,000', 'lead_status': 'Hot', 'bogus': 'x'}})
    assert r.status_code == 201, r.json
    jane = r.json['id']
    assert client.post('/api/contacts', json={'phone': '5551112222'}).status_code == 409  # dedupe
    assert client.post('/api/contacts', json={'phone': '12'}).status_code == 400
    r = client.get(f'/api/contacts/{jane}').json
    ct = r['contact']
    assert ct['name'] == 'Jane Doe' and ct['phone'] == '+15551112222' and ct['email'] == 'jane@x.com' and ct['state'] == 'TX'
    assert ct['custom_fields'] == {'property_value': 350000, 'lead_status': 'Hot'}
    assert sorted(t['name'] for t in r['tags']) == ['hot', 'roofing']
    assert ct['tags'] == 'hot, roofing'

    # CSV import with BOM, mapping, new custom field, dedupe/update
    csv_text = '\ufeffFirst Name,Last Name,Mobile Phone,E-mail,Zip,Notes,Lot Size,Bad\n' \
               'Bob,Smith,(555) 333-4444,bob@x.com,78701,likes trees,2 acres,\n' \
               'Jane,,555.111.2222,,,,,\n' \
               'NoContact,Guy,123,,,,,\n' \
               'Cara,Lee,5554445555.0,cara@x.com,73301,,,\n'
    r = client.post('/api/contacts/import/preview', data={'file': (io.BytesIO(csv_text.encode('utf-8')), 'leads.csv')}, content_type='multipart/form-data')
    assert r.status_code == 200, r.json
    p = r.json
    assert p['total_rows'] == 4
    sm = p['suggested_mapping']
    assert sm['First Name'] == 'first_name' and sm['Mobile Phone'] == 'phone' and sm['E-mail'] == 'email' and sm['Zip'] == 'postal_code' and sm['Notes'] == 'notes'
    mapping = dict(sm)
    mapping['Lot Size'] = 'new:Lot Size|text'
    r = client.post(f"/api/contacts/import/{p['import_id']}/start", json={'mapping': mapping, 'tags': 'imported', 'duplicate_mode': 'update'})
    assert r.status_code == 200, r.json
    A.run_import_job  # started in a thread; wait for it
    import time
    for _ in range(50):
        st = client.get(f"/api/contacts/import/{p['import_id']}").json
        if st['status'] in ('completed', 'failed'):
            break
        time.sleep(0.1)
    assert st['status'] == 'completed', st
    assert (st['created'], st['updated'], st['skipped']) == (2, 1, 1), st
    r = client.get('/api/contacts?q=bob').json
    assert r['total'] == 1
    bob = r['contacts'][0]
    assert bob['custom_fields'].get('lot_size') == '2 acres' and bob['postal_code'] == '78701'
    assert any(t['name'] == 'imported' for t in bob['tag_list'])
    r = client.get(f"/api/contacts/{bob['id']}").json
    assert r['notes'][0]['body'] == 'likes trees'
    r = client.get(f'/api/contacts/{jane}').json
    assert r['contact']['first_name'] == 'Jane' and r['contact']['last_name'] == 'Doe'  # blank cells don't wipe data
    assert 'imported' in [t['name'] for t in r['tags']]

    # filters
    def count(filters, match='all', q=''):
        r = client.get('/api/contacts', query_string={'filters': json.dumps(filters), 'match': match, 'q': q})
        assert r.status_code == 200, r.json
        return r.json['total']
    assert count([]) == 3
    assert count([{'field': 'tags', 'operator': 'has_tag', 'value': 'HOT'}]) == 1
    assert count([{'field': 'tags', 'operator': 'not_has_tag', 'value': 'hot'}]) == 2
    assert count([{'field': 'cf.property_value', 'operator': 'gt', 'value': '300000'}]) == 1
    assert count([{'field': 'state', 'operator': 'is', 'value': 'tx'}]) == 1
    assert count([{'field': 'email', 'operator': 'ends_with', 'value': '@x.com'}]) == 3
    assert count([{'field': 'postal_code', 'operator': 'starts_with', 'value': '787'}, {'field': 'postal_code', 'operator': 'starts_with', 'value': '733'}], 'any') == 2
    assert count([{'field': 'city', 'operator': 'is_empty'}]) == 2
    assert count([{'field': 'created_at', 'operator': 'in_last_days', 'value': '1'}]) == 3
    assert count([{'field': 'dnd', 'operator': 'is', 'value': 'false'}]) == 3
    assert count([], q='555-333') == 1
    assert count([{'field': 'cf.lot_size', 'operator': 'contains', 'value': '50%'}]) == 0
    assert client.get('/api/contacts', query_string={'filters': json.dumps([{'field': 'x;drop', 'operator': 'is', 'value': '1'}])}).status_code == 400
    assert client.get('/api/contacts?tag=hot').json['total'] == 1  # legacy param
    r = client.get('/api/contacts?per_page=2&page=2&sort=first_name&dir=asc').json
    assert r['total'] == 3 and len(r['contacts']) == 1 and r['contacts'][0]['first_name'] == 'Jane'

    # smart list
    r = client.post('/api/smart-lists', json={'name': 'Texas', 'filters': {'conditions': [{'field': 'postal_code', 'operator': 'starts_with', 'value': '7'}], 'match': 'all'}})
    assert r.status_code == 201
    sl = client.get('/api/smart-lists').json['smart_lists'][0]
    assert sl['contact_count'] == 2

    # merge fields
    r = client.post('/api/merge-fields/preview', json={'text': 'Hi {{contact.first_name}} {{contact.lead_status|unknown}} {{ contact.nickname | default: "pal" }} at {{location.name}} {first_name} {{user.email}}', 'contact_id': jane}).json
    assert r['rendered'] == 'Hi Jane Hot pal at Kold Biz Jane owner@example.com', r
    groups = client.get('/api/merge-fields').json['groups']
    assert any(f['token'] == '{{contact.property_value}}' for g in groups for f in g['fields'])

    # bulk: tag via select_all filter, dnd
    r = client.post('/api/contacts/bulk', json={'action': 'add_tag', 'tags': 'texas', 'select_all': True, 'filters': [{'field': 'postal_code', 'operator': 'starts_with', 'value': '7'}]})
    assert r.json['tagged'] == 2, r.json
    r = client.post('/api/contacts/bulk', json={'action': 'update_field', 'field': 'cf.lead_status', 'value': 'Cold', 'contact_ids': [bob['id']]})
    assert r.status_code == 200
    assert client.get(f"/api/contacts/{bob['id']}").json['contact']['custom_fields']['lead_status'] == 'Cold'

    # campaign with merge fields; DND contact skipped
    cara = client.get('/api/contacts?q=cara').json['contacts'][0]['id']
    client.patch(f'/api/contacts/{cara}', json={'dnd': 1})
    r = client.post('/api/campaigns', json={'name': 'TX blast', 'message': 'Hey {{contact.first_name|there}}, {{location.name}} here', 'audience': {'type': 'tag', 'tag': 'texas'}})
    assert r.status_code == 201 and r.json['recipients'] == 2, r.json
    camp = r.json['id']
    SENT.clear()
    assert client.post(f'/api/campaigns/{camp}/send').status_code == 200
    run_workers()
    a = client.get(f'/api/campaigns/{camp}/analytics').json
    assert a['status'] == 'completed' and a['sent'] == 1 and a['skipped'] == 1, a
    assert SENT == [('+15553334444', 'Hey Bob, Kold Biz here')], SENT
    # reply counts + conversation recorded + STOP handling
    r = client.post('/webhooks/sms/twilio', data={'From': '+15553334444', 'To': '+15552223333', 'Body': 'who is this'})
    assert r.status_code == 200
    a = client.get(f'/api/campaigns/{camp}/analytics').json
    assert a['replied'] == 1 and a['reply_rate'] == 100.0
    convs = client.get('/api/conversations').json['conversations']
    assert convs[0]['unread'] == 1 and convs[0]['last_message'] == 'who is this'
    client.post('/webhooks/sms/twilio', data={'From': '+15553334444', 'To': '+15552223333', 'Body': 'STOP'})
    assert client.get(f"/api/contacts/{bob['id']}").json['contact']['dnd'] == 1
    r = client.post(f"/api/conversations/{convs[0]['id']}/reply", json={'body': 'sorry'})
    assert r.status_code == 400 and 'DND' in r.json['error']

    # drip campaign
    for i in range(5):
        client.post('/api/contacts', json={'first_name': f'D{i}', 'phone': f'555600000{i}', 'tags': 'drip'})
    r = client.post('/api/campaigns', json={'name': 'drip', 'message': 'x', 'audience': {'type': 'tag', 'tag': 'drip'}, 'drip_size': 2, 'drip_interval': 10})
    dc = r.json['id']
    client.post(f'/api/campaigns/{dc}/send')
    A.run_campaign_batch(dc)
    a = client.get(f'/api/campaigns/{dc}/analytics').json
    assert a['sent'] == 2 and a['pending'] == 3 and a['next_batch_at'], a
    assert client.post(f'/api/campaigns/{dc}/pause').status_code == 200

    # workflows: tag trigger, wait, condition, update field, merge fields
    wf = {'name': 'Hot lead', 'trigger_type': 'tag_added', 'trigger_config': {'tag': 'vip', 'stop_on_reply': True}, 'status': 'published', 'steps': [
        {'action': 'send_sms', 'config': {'message': 'Hi {{contact.first_name}}!'}},
        {'action': 'update_field', 'config': {'field': 'cf.lead_status', 'value': 'Hot'}},
        {'action': 'condition', 'config': {'conditions': [{'field': 'cf.lead_status', 'operator': 'is', 'value': 'Hot'}]}},
        {'action': 'wait', 'config': {'minutes': 60}},
        {'action': 'send_sms', 'config': {'message': 'Follow up {{contact.first_name}}'}},
    ]}
    assert client.post('/api/workflows', json=dict(wf, steps=[{'action': 'wait', 'config': {'minutes': 0}}])).status_code == 400
    r = client.post('/api/workflows', json=wf)
    assert r.status_code == 201, r.json
    wid = r.json['id']
    d0 = client.get('/api/contacts?q=D0').json['contacts'][0]['id']
    SENT.clear()
    client.post(f'/api/contacts/{d0}/tags', json={'tags': ['VIP']})
    import time as _t
    _t.sleep(0.5)
    drain_workflows()
    assert SENT == [('+15556000000', 'Hi D0!')], SENT
    c = A.db()
    enr = c.execute('SELECT * FROM workflow_enrollments WHERE workflow_id=?', (wid,)).fetchone()
    assert enr['current_step'] == 3 and enr['next_run_at'], dict(enr)
    c.execute("UPDATE workflow_enrollments SET next_run_at='2000-01-01T00:00:00+00:00' WHERE id=?", (enr['id'],))
    c.commit()
    c.close()
    drain_workflows()
    assert SENT[-1] == ('+15556000000', 'Follow up D0'), SENT
    logs = client.get(f'/api/workflows/{wid}/logs').json
    assert logs['enrollments'][0]['status'] == 'completed'
    # no re-entry by default
    client.delete(f'/api/contacts/{d0}/tags/VIP')
    client.post(f'/api/contacts/{d0}/tags', json={'tags': ['vip']})
    c = A.db()
    assert c.execute('SELECT COUNT(*) FROM workflow_enrollments WHERE workflow_id=?', (wid,)).fetchone()[0] == 1
    c.close()

    # condition false stops; stop_on_reply
    wf2 = {'name': 'cond', 'trigger_type': 'manual', 'status': 'published', 'trigger_config': {'stop_on_reply': True}, 'steps': [
        {'action': 'condition', 'config': {'field': 'tags', 'operator': 'contains', 'value': 'nope'}},
        {'action': 'send_sms', 'config': {'message': 'should not send'}}]}
    w2 = client.post('/api/workflows', json=wf2).json['id']
    d1 = client.get('/api/contacts?q=D1').json['contacts'][0]['id']
    r = client.post('/api/contacts/bulk', json={'action': 'add_to_workflow', 'workflow_id': w2, 'contact_ids': [d1]})
    assert r.json['enrolled'] == 1
    SENT.clear()
    drain_workflows()
    assert SENT == []

    # forms: dedupe + custom field mapping + CORS + merge auto reply
    fr = client.post('/api/forms', json={'name': 'Quote', 'auto_reply': 'Thanks {{contact.first_name}}!'}).json
    key = fr['form_key']
    pub = A.app.test_client()
    r = pub.post(f'/api/forms/{key}/submit', json={'first_name': 'Fred', 'phone': '5557778888', 'lead_status': 'New', 'budget': '5k', 'message': 'need a quote'})
    assert r.status_code == 200 and r.headers['Access-Control-Allow-Origin'] == '*'
    fid = r.json['contact_id']
    r = pub.post(f'/api/forms/{key}/submit', json={'name': 'Fred Flint', 'phone': '+1 555 777 8888'})
    assert r.json['contact_id'] == fid
    fc = client.get(f'/api/contacts/{fid}').json
    assert fc['contact']['custom_fields']['lead_status'] == 'New' and 'budget: 5k' in fc['notes'][-1]['body']
    assert fc['messages'][0]['body'] == 'need a quote'
    r = pub.post(f'/api/forms/{key}/submit', data={'name': '<img src=x onerror=alert(1)>', 'email': 'xss@x.com'})
    assert r.status_code == 200 and b'Thanks' in r.data

    # export respects filters and includes custom fields
    r = client.get('/api/contacts/export', query_string={'filters': json.dumps([{'field': 'tags', 'operator': 'has_tag', 'value': 'texas'}])})
    text = r.data.decode('utf-8-sig')
    lines = text.strip().splitlines()
    assert len(lines) == 3 and 'Property Value' in lines[0] and 'Lot Size' in lines[0]

    # delete contact with conversation/notes/tags (FK bug in old version)
    r = client.delete(f"/api/contacts/{bob['id']}")
    assert r.status_code == 200 and r.json['deleted'] == 1

    # sub-accounts + switching (was a 500 before)
    r = client.post('/api/accounts', json={'name': 'Waters Tree'})
    assert r.status_code == 201
    sub = r.json['account']['id']
    accts = client.get('/api/accounts').json
    assert accts['home']['id'] == 1 and accts['sub_accounts'][0]['id'] == sub
    assert client.post(f'/api/accounts/{sub}/switch').status_code == 200
    assert client.get('/api/me').json['id'] == sub
    assert client.get('/api/contacts').json['total'] == 0
    assert client.post('/api/accounts/switch-back').status_code == 200
    assert client.get('/api/me').json['id'] == 1
    assert client.post('/api/accounts/999/switch').status_code == 404

    # API key auth still works
    key = client.get('/api/settings').json['api_key']
    anon = A.app.test_client()
    assert anon.get('/api/contacts').status_code == 401
    assert anon.get('/api/contacts', headers={'X-API-Key': key}).status_code == 200

    # code brute force protection
    anon.post('/api/auth/login', json={'email': 'owner@example.com'})
    for _ in range(5):
        anon.post('/api/auth/verify', json={'email': 'owner@example.com', 'code': '999999' if CODES['owner@example.com'] != '999999' else '111111'})
    r = anon.post('/api/auth/verify', json={'email': 'owner@example.com', 'code': CODES['owner@example.com']})
    assert r.status_code == 401

    # dashboard + stats render
    assert client.get('/dashboard').status_code == 200
    st = client.get('/api/stats').json
    assert st['contacts'] >= 5
    print('ALL TESTS PASSED')


def test_legacy_db_migration():
    """An old-schema DB (like the live one) must upgrade in place."""
    path = os.path.join(TMP, 'legacy.db')
    c = sqlite3.connect(path)
    c.executescript('''
    CREATE TABLE accounts (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, api_key TEXT UNIQUE NOT NULL, twilio_sid TEXT DEFAULT '', twilio_token TEXT DEFAULT '', twilio_phone TEXT DEFAULT '', sendivo_key TEXT DEFAULT '', sendivo_base TEXT DEFAULT '', sms_webhook_url TEXT DEFAULT '', auto_reply TEXT DEFAULT '', auto_reply_enabled INTEGER DEFAULT 0, ai_provider TEXT DEFAULT '', ai_key TEXT DEFAULT '', ai_model TEXT DEFAULT '', ai_prompt TEXT DEFAULT '', ai_enabled INTEGER DEFAULT 0, active INTEGER DEFAULT 1, created_at TEXT NOT NULL);
    CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL, email TEXT UNIQUE NOT NULL, name TEXT DEFAULT '', is_admin INTEGER DEFAULT 0, active INTEGER DEFAULT 1, created_at TEXT NOT NULL);
    CREATE TABLE login_codes (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL, code TEXT NOT NULL, expires_at TEXT NOT NULL, used INTEGER DEFAULT 0, created_at TEXT NOT NULL);
    CREATE TABLE contacts (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL, name TEXT DEFAULT '', phone TEXT DEFAULT '', email TEXT DEFAULT '', source TEXT DEFAULT '', tags TEXT DEFAULT '', notes TEXT DEFAULT '', custom_fields TEXT DEFAULT '{}', dnd INTEGER DEFAULT 0, created_at TEXT NOT NULL);
    CREATE TABLE campaigns (id TEXT PRIMARY KEY, account_id INTEGER NOT NULL, name TEXT NOT NULL, message TEXT NOT NULL, status TEXT DEFAULT 'draft', sent_count INTEGER DEFAULT 0, drip_size INTEGER DEFAULT 0, drip_interval INTEGER DEFAULT 0, created_at TEXT NOT NULL);
    INSERT INTO accounts(name, api_key, created_at) VALUES ('Old', 'ok_old', '2026-01-01T00:00:00+00:00');
    INSERT INTO users(account_id, email, created_at) VALUES (1, 'old@x.com', '2026-01-01');
    INSERT INTO contacts(account_id, name, phone, tags, custom_fields, created_at) VALUES (1, 'Old Timer', '+15550001111', 'a, b', '', '2026-01-01T00:00:00.123456+00:00');
    INSERT INTO campaigns(id, account_id, name, message, status, created_at) VALUES ('c1', 1, 'n', 'm', 'scheduled:2030-01-01T10:00:00Z', '2026-01-01');
    ''')
    c.commit()
    c.close()
    old = A.DB_PATH
    A.DB_PATH = path
    try:
        A.init_db()
        A.init_db()  # idempotent
        c = A.db()
        r = c.execute('SELECT * FROM contacts').fetchone()
        assert (r['first_name'], r['last_name']) == ('Old', 'Timer')
        assert c.execute('SELECT COUNT(*) FROM contact_tags').fetchone()[0] == 2
        assert c.execute('SELECT parent_account_id FROM accounts').fetchone()[0] is None
        camp = c.execute('SELECT * FROM campaigns').fetchone()
        assert camp['status'] == 'scheduled' and camp['scheduled_at'].startswith('2030-01-01T10:00:00')
        c.close()
    finally:
        A.DB_PATH = old
    print('MIGRATION TEST PASSED')


def test_v2_features():
    """Pipelines, calendars/booking, email campaigns + unsubscribe, merge, twilio signature."""
    import time as _t
    from datetime import datetime, timedelta, timezone
    client = A.app.test_client()
    login(client, 'owner@example.com') if 'owner@example.com' in CODES else None
    if client.get('/api/me').status_code != 200:
        client.post('/api/setup', json={'name': 'Kold Biz', 'email': 'owner@example.com'})
        login(client, 'owner@example.com')
    # make sure we are on the home account
    client.post('/api/accounts/switch-back')

    # --- pipelines / opportunities
    pl = client.get('/api/pipelines').json['pipelines']
    assert pl and [s['name'] for s in pl[0]['stages']][:2] == ['New Lead', 'Contacted']
    pid = pl[0]['id']
    s0, s1 = pl[0]['stages'][0]['id'], pl[0]['stages'][1]['id']
    wf = client.post('/api/workflows', json={'name': 'stage', 'trigger_type': 'opportunity_stage_changed', 'status': 'published',
                                             'trigger_config': {'pipeline_id': pid, 'stage_id': s1, 'allow_reentry': True},
                                             'steps': [{'action': 'add_tag', 'config': {'tag': 'contacted-stage'}}]}).json['id']
    r = client.post('/api/opportunities', json={'pipeline_id': pid, 'new_contact': {'first_name': 'Opp', 'last_name': 'Person', 'phone': '5559990000'}, 'value': '$2,500'})
    assert r.status_code == 201, r.json
    oid, ocid = r.json['id'], r.json['contact_id']
    assert client.patch(f'/api/opportunities/{oid}', json={'stage_id': s1}).status_code == 200
    _t.sleep(0.4)
    drain_workflows()
    tags = [t['name'] for t in client.get(f'/api/contacts/{ocid}').json['tags']]
    assert 'contacted-stage' in tags, tags
    ops = client.get(f'/api/opportunities?pipeline_id={pid}').json['opportunities']
    assert ops[0]['value'] == 2500 and ops[0]['stage_name'] == 'Contacted'
    assert client.get('/api/contacts', query_string={'filters': json.dumps([{'field': 'opportunity_stage', 'operator': 'is', 'value': str(s1)}])}).json['total'] == 1
    r = client.post('/api/merge-fields/preview', json={'text': '{{opportunity.name}} {{opportunity.value}} {{opportunity.stage}}', 'contact_id': ocid}).json
    assert r['rendered'] == 'Opp Person 2,500 Contacted', r
    # stages edit: rename, add, remove stage with deal -> moves to first
    stages = client.get('/api/pipelines').json['pipelines'][0]['stages']
    new = [{'id': stages[0]['id'], 'name': 'Fresh'}] + [{'id': s['id'], 'name': s['name']} for s in stages[2:]] + [{'name': 'Lost Cause'}]
    p2 = client.patch(f'/api/pipelines/{pid}', json={'stages': new}).json['pipeline']
    assert p2['stages'][0]['name'] == 'Fresh' and p2['stages'][-1]['name'] == 'Lost Cause' and p2['stages'][0]['open_count'] == 1
    # workflow action creates/moves opportunity
    wfo = client.post('/api/workflows', json={'name': 'to pipe', 'trigger_type': 'manual', 'status': 'published',
                                              'steps': [{'action': 'opportunity', 'config': {'pipeline_id': pid, 'stage_id': p2['stages'][1]['id'], 'value': '99'}}]}).json['id']
    cid2 = client.post('/api/contacts', json={'first_name': 'Wf', 'phone': '5559990001'}).json['id']
    client.post('/api/contacts/bulk', json={'action': 'add_to_workflow', 'workflow_id': wfo, 'contact_ids': [cid2]})
    drain_workflows()
    o2 = client.get(f'/api/opportunities?contact_id={cid2}').json['opportunities']
    assert len(o2) == 1 and o2[0]['value'] == 99 and o2[0]['stage_id'] == p2['stages'][1]['id'], o2
    assert client.patch(f'/api/opportunities/{oid}', json={'status': 'won'}).status_code == 200
    assert client.get(f'/api/opportunities?pipeline_id={pid}&status=won').json['opportunities'][0]['id'] == oid

    # --- calendars / booking
    r = client.post('/api/calendars', json={'name': 'Free Estimate', 'duration': 30, 'slot_interval': 30, 'min_notice_minutes': 0, 'days_ahead': 7,
                                            'timezone': 'America/Chicago', 'availability': {d: [['00:00', '23:59']] for d in ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun']}})
    assert r.status_code == 201, r.json
    cal = r.json['calendar']
    slug = cal['slug']
    pub = A.app.test_client()
    info = pub.get(f'/api/public/calendars/{slug}').json
    assert info['name'] == 'Free Estimate' and len(info['slots']) > 40
    slot = info['slots'][3]
    SENT.clear()
    r = pub.post(f'/api/public/calendars/{slug}/book', json={'start_at': slot, 'first_name': 'Booker', 'phone': '5558887777', 'email': 'b@x.com'})
    assert r.status_code == 200, r.json
    r2 = pub.post(f'/api/public/calendars/{slug}/book', json={'start_at': slot, 'first_name': 'Late', 'phone': '5558887776'})
    assert r2.status_code == 409  # double booking blocked
    assert slot not in pub.get(f'/api/public/calendars/{slug}').json['slots']
    assert pub.get(f'/book/{slug}').status_code == 200
    _t.sleep(0.6)
    assert any('5558887777' in to for to, _ in SENT) and 'booked' in SENT[-1][1], SENT
    bk = client.get('/api/contacts?q=Booker').json['contacts'][0]
    appts = client.get(f"/api/appointments?contact_id={bk['id']}").json['appointments']
    assert len(appts) == 1 and appts[0]['status'] == 'confirmed'
    r = client.post('/api/merge-fields/preview', json={'text': '{{appointment.calendar}} {{appointment.cancel_link}}', 'contact_id': bk['id']}).json
    assert r['rendered'].startswith('Free Estimate http') and '/appointments/' in r['rendered']
    assert client.get('/api/contacts', query_string={'filters': json.dumps([{'field': 'has_appointment', 'operator': 'is', 'value': 'true'}])}).json['total'] == 1
    # before-appointment wait
    wfr = client.post('/api/workflows', json={'name': 'remind', 'trigger_type': 'manual', 'status': 'published', 'steps': [
        {'action': 'wait', 'config': {'mode': 'before_appointment', 'minutes': 30}}, {'action': 'add_tag', 'config': {'tag': 'reminded'}}]}).json['id']
    client.post('/api/contacts/bulk', json={'action': 'add_to_workflow', 'workflow_id': wfr, 'contact_ids': [bk['id']]})
    drain_workflows()
    c = A.db()
    e = c.execute('SELECT * FROM workflow_enrollments WHERE workflow_id=?', (wfr,)).fetchone()
    expected = A.parse_iso(appts[0]['start_at']) - timedelta(minutes=30)
    assert A.parse_iso(e['next_run_at']) == expected or e['current_step'] == 1, dict(e)
    c.close()
    # cancel via public manage link
    token = A.db().execute('SELECT cancel_token FROM appointments WHERE id=?', (appts[0]['id'],)).fetchone()[0]
    assert pub.post(f'/appointments/{token}').status_code == 200
    assert client.get(f"/api/appointments?contact_id={bk['id']}").json['appointments'][0]['status'] == 'cancelled'
    assert slot in pub.get(f'/api/public/calendars/{slug}').json['slots']
    # manual appointment + conflict
    start = A.parse_iso(info['slots'][10])
    r = client.post('/api/appointments', json={'calendar_id': cal['id'], 'contact_id': bk['id'], 'start_at': A.to_iso(start), 'send_confirmation': False})
    assert r.status_code == 201
    r = client.post('/api/appointments', json={'calendar_id': cal['id'], 'contact_id': bk['id'], 'start_at': A.to_iso(start + timedelta(minutes=10)), 'send_confirmation': False})
    assert r.status_code == 409

    # --- email campaign + unsubscribe + open tracking
    EMAILS = []
    A.send_email = lambda to, subject, body, **kw: EMAILS.append((to, subject, body, kw)) or True
    try:
        ids = [client.post('/api/contacts', json={'first_name': n, 'email': f'{n.lower()}@mail.com', 'tags': 'newsletter'}).json['id'] for n in ('Em1', 'Em2')]
        r = client.post('/api/campaigns', json={'name': 'News', 'channel': 'email', 'subject': 'Hi {{contact.first_name}}', 'message': 'Body for {{contact.first_name}}',
                                                'audience': {'type': 'tag', 'tag': 'newsletter'}})
        assert r.status_code == 201, r.json
        assert client.post('/api/campaigns', json={'name': 'x', 'channel': 'email', 'message': 'y', 'audience': {'type': 'all'}}).status_code == 400
        client.post(f"/api/campaigns/{r.json['id']}/send")
        run_workers()
        assert sorted(e[1] for e in EMAILS) == ['Hi Em1', 'Hi Em2'], EMAILS
        kw = EMAILS[0][3]
        assert 'List-Unsubscribe' in kw['headers'] and '/u/' in EMAILS[0][2]
        import re as _re
        pix = _re.search(r'(/e/o/\d+/\w+\.gif)', kw['html']).group(1)
        assert pub.get(pix).status_code == 200
        a = client.get(f"/api/campaigns/{r.json['id']}/analytics").json
        assert a['sent'] == 2 and a['opened'] == 1 and a['open_rate'] == 50.0, a
        unsub = _re.search(r'(/u/\d+/\w+)', EMAILS[0][2]).group(1)
        assert pub.get(unsub.rsplit('/', 1)[0] + '/bad').status_code == 404
        assert pub.post(unsub).status_code == 200
        uid = int(unsub.split('/')[2])
        assert client.get(f'/api/contacts/{uid}').json['contact']['email_dnd'] == 1
        r = client.post(f'/api/contacts/{uid}/email', json={'subject': 's', 'body': 'b'})
        assert r.status_code == 400 and 'unsubscribed' in r.json['error']
        th = client.get(f'/api/contacts/{uid}').json['messages']
        assert th[-1]['channel'] == 'email' and th[-1]['subject'].startswith('Hi ')
    finally:
        A.send_email = fake_email

    # --- duplicates + merge
    a1 = client.post('/api/contacts', json={'first_name': 'Dup', 'phone': '5551230000', 'tags': 'a'}).json['id']
    a2 = client.post('/api/contacts', json={'first_name': 'Dup', 'last_name': 'Two', 'phone': '5551230000', 'email': 'dup@x.com', 'tags': 'b', 'allow_duplicate': True}).json['id']
    client.post(f'/api/contacts/{a2}/notes', json={'body': 'note on dup2'})
    groups = client.get('/api/contacts/duplicates').json['groups']
    g1 = next(g for g in groups if g['match'] == 'phone' and g['value'] == '+15551230000')
    assert {x['id'] for x in g1['contacts']} == {a1, a2}
    r = client.post('/api/contacts/merge', json={'primary_id': a1, 'ids': [a2]})
    assert r.status_code == 200 and r.json['merged'] == 1, r.json
    m = client.get(f'/api/contacts/{a1}').json
    assert m['contact']['email'] == 'dup@x.com' and m['contact']['last_name'] == 'Two' and m['contact']['name'] == 'Dup Two'
    assert sorted(t['name'] for t in m['tags']) == ['a', 'b'] and m['notes'][0]['body'] == 'note on dup2'
    assert client.get(f'/api/contacts/{a2}').status_code == 404

    # --- twilio signature validation
    os.environ['TWILIO_VALIDATE'] = 'true'
    import base64, hmac as _h
    url = 'http://localhost/webhooks/sms/twilio'
    params = {'From': '+15557770000', 'To': '+15552223333', 'Body': 'hello sig'}
    good = base64.b64encode(_h.new(b'secrettoken', (url + ''.join(k + params[k] for k in sorted(params))).encode(), 'sha1').digest()).decode()
    assert pub.post('/webhooks/sms/twilio', data=params, headers={'X-Twilio-Signature': 'bad'}).status_code == 403
    assert pub.post('/webhooks/sms/twilio', data=params).status_code == 403
    assert pub.post('/webhooks/sms/twilio', data=params, headers={'X-Twilio-Signature': good}).status_code == 200
    assert client.get('/api/contacts?q=5557770000').json['total'] == 1
    print('V2 TESTS PASSED')


def test_google_and_bulk():
    import time as _t
    from datetime import timedelta
    from urllib.parse import urlparse, parse_qs
    client = A.app.test_client()
    login(client, 'owner@example.com')
    client.post('/api/accounts/switch-back')

    # ---------- bulk actions history + new bulk actions
    ids = [client.post('/api/contacts', json={'first_name': f'Bulk{i}', 'phone': f'55544400{i:02d}'}).json['id'] for i in range(3)]
    r = client.post('/api/contacts/bulk', json={'action': 'add_tag', 'tags': 'bulk-a', 'contact_ids': ids})
    assert r.status_code == 200 and r.json['tagged'] == 3
    pl = client.get('/api/pipelines').json['pipelines'][0]
    r = client.post('/api/contacts/bulk', json={'action': 'add_to_pipeline', 'pipeline_id': pl['id'], 'stage_id': pl['stages'][1]['id'], 'value': '500', 'contact_ids': ids})
    assert r.status_code == 200 and r.json['updated'] == 3, r.json
    assert len([o for o in client.get(f"/api/opportunities?pipeline_id={pl['id']}").json['opportunities'] if o['contact_id'] in ids]) == 3
    wf = client.post('/api/workflows', json={'name': 'bulk wf', 'trigger_type': 'manual', 'status': 'published',
                                             'steps': [{'action': 'wait', 'config': {'minutes': 600}}, {'action': 'add_tag', 'config': {'tag': 'x'}}]}).json['id']
    assert client.post('/api/contacts/bulk', json={'action': 'add_to_workflow', 'workflow_id': wf, 'contact_ids': ids}).json['enrolled'] == 3
    drain_workflows()
    assert client.post('/api/contacts/bulk', json={'action': 'remove_from_workflow', 'workflow_id': wf, 'contact_ids': ids[:2]}).json['removed'] == 2
    client.post('/api/campaigns', json={'name': 'Bulk camp', 'message': 'hi', 'contact_ids': ids})
    acts = client.get('/api/bulk-actions').json['actions']
    titles = [a['title'] for a in acts]
    assert 'Added tags: bulk-a' in titles and any(x.startswith('Added to pipeline') for x in titles) and any(x.startswith('Removed from workflow') for x in titles), titles
    assert any(a['kind'] == 'campaign' and a['title'] == 'SMS campaign: Bulk camp' and a['total'] == 3 for a in acts)
    assert any(a['kind'] == 'import' for a in acts)  # from the CSV import test
    assert all(a['kind'] == 'bulk' for a in client.get('/api/bulk-actions?kind=bulk').json['actions'])

    # ---------- google calendar
    calls = []
    state = {'events': {}, 'busy': [], 'n': 0}
    class R:
        def __init__(self, code, data):
            self.status_code, self._d = code, data
            self.content = b'x' if data is not None else b''
            self.text = json.dumps(data)
        def json(self):
            return self._d
    def fake(method, url, **kw):
        calls.append((method, url, kw))
        if url == A.GOOGLE_TOKEN_URL:
            data = kw['data']
            if data['grant_type'] == 'authorization_code':
                assert data['code'] == 'good-code'
                return R(200, {'access_token': 'at1', 'refresh_token': 'rt1', 'expires_in': 3600, 'scope': A.GOOGLE_SCOPES})
            return R(200, {'access_token': 'at2', 'expires_in': 3600})
        if url == A.GOOGLE_USERINFO_URL:
            return R(200, {'email': 'karston@gmail.com'})
        if url == A.GOOGLE_REVOKE_URL:
            return R(200, {})
        assert kw['headers']['Authorization'].startswith('Bearer at'), kw
        path = url[len(A.GOOGLE_CAL_API):]
        if path == '/users/me/calendarList':
            return R(200, {'items': [{'id': 'team@group.calendar.google.com', 'summary': 'Team'}, {'id': 'karston@gmail.com', 'summary': 'Karston', 'primary': True}]})
        if path == '/freeBusy':
            gid = kw['json']['items'][0]['id']
            return R(200, {'calendars': {gid: {'busy': state['busy']}}})
        if path.endswith('/events') and method == 'POST':
            state['n'] += 1
            eid = f"ev{state['n']}"
            state['events'][eid] = kw['json']
            return R(200, {'id': eid})
        if '/events/' in path:
            eid = path.rsplit('/', 1)[1]
            if method == 'PATCH':
                state['events'][eid].update(kw['json'])
                return R(200, {'id': eid})
            if method == 'DELETE':
                state['events'].pop(eid, None)
                return R(204, None)
        raise AssertionError((method, url))
    orig = A._g_http
    A._g_http = fake
    try:
        g = client.get('/api/integrations').json['google']
        assert g['configured'] is False and g['can_configure'] is True and g['redirect_uri'].endswith('/oauth/google/callback')
        assert client.put('/api/integrations/google/config', json={'client_id': 'bad', 'client_secret': 's'}).status_code == 400
        assert client.put('/api/integrations/google/config', json={'client_id': '123-abc.apps.googleusercontent.com', 'client_secret': 'sec'}).status_code == 200
        assert client.get('/api/integrations').json['google']['configured'] is True
        r = client.get('/api/integrations/google/connect')
        assert r.status_code == 302 and r.headers['Location'].startswith(A.GOOGLE_AUTH_URL)
        q = parse_qs(urlparse(r.headers['Location']).query)
        assert q['access_type'] == ['offline'] and 'calendar.events' in q['scope'][0] and q['client_id'] == ['123-abc.apps.googleusercontent.com']
        st = q['state'][0]
        bad = client.get('/oauth/google/callback?code=good-code&state=' + st[:-3] + 'xyz')
        assert 'google_error' in bad.headers['Location']
        r = client.get('/api/integrations/google/connect')  # fresh nonce (the bad attempt doesn't consume it, but keep realistic)
        st = parse_qs(urlparse(r.headers['Location']).query)['state'][0]
        ok = client.get('/oauth/google/callback?code=good-code&state=' + st)
        assert 'google=connected' in ok.headers['Location'], ok.headers['Location']
        conns = client.get('/api/integrations').json['google']['connections']
        assert len(conns) == 1 and conns[0]['google_email'] == 'karston@gmail.com'
        conn_id = conns[0]['id']
        gc = client.get(f'/api/integrations/google/{conn_id}/calendars').json['calendars']
        assert gc[0]['primary'] and gc[0]['id'] == 'karston@gmail.com'
        # calendar linked to google
        cal = client.post('/api/calendars', json={'name': 'Google Synced', 'duration': 60, 'slot_interval': 60, 'min_notice_minutes': 0, 'days_ahead': 5, 'timezone': 'UTC',
                                                  'availability': {d: [['00:00', '23:59']] for d in A.WEEKDAYS}}).json['calendar']
        assert client.patch(f"/api/calendars/{cal['id']}", json={'google_connection_id': 99999}).status_code == 400
        r = client.patch(f"/api/calendars/{cal['id']}", json={'google_connection_id': conn_id, 'google_calendar_id': 'karston@gmail.com', 'google_check_busy': True})
        assert r.status_code == 200 and r.json['calendar']['google_connection_id'] == conn_id
        pub = A.app.test_client()
        slots = pub.get(f"/api/public/calendars/{cal['slug']}").json['slots']
        blocked = slots[2]
        A.google_cache_clear()
        bs = A.parse_iso(blocked)
        state['busy'] = [{'start': A.to_iso(bs + timedelta(minutes=15)), 'end': A.to_iso(bs + timedelta(minutes=45))}]
        slots2 = pub.get(f"/api/public/calendars/{cal['slug']}").json['slots']
        assert blocked not in slots2 and slots[1] in slots2 and slots[3] in slots2, 'google busy time must block the overlapping slot'
        assert pub.post(f"/api/public/calendars/{cal['slug']}/book", json={'start_at': blocked, 'first_name': 'G', 'phone': '5553331111'}).status_code == 409
        r = pub.post(f"/api/public/calendars/{cal['slug']}/book", json={'start_at': slots[3], 'first_name': 'Gina', 'last_name': 'Sync', 'phone': '5553332222', 'notes': 'gate code 12'})
        assert r.status_code == 200
        _t.sleep(0.8)
        appt = client.get(f"/api/appointments?calendar_id={cal['id']}").json['appointments'][0]
        assert appt['google_event_id'] == 'ev1', appt
        ev = state['events']['ev1']
        assert ev['summary'] == 'Google Synced — Gina Sync' and 'gate code 12' in ev['description'] and A.parse_iso(ev['start']['dateTime']) == A.parse_iso(slots[3])
        # reschedule -> patch
        new_start = A.parse_iso(slots[4])
        assert client.patch(f"/api/appointments/{appt['id']}", json={'start_at': A.to_iso(new_start)}).status_code == 200
        _t.sleep(0.6)
        assert A.parse_iso(state['events']['ev1']['start']['dateTime']) == new_start
        # cancel -> delete
        assert client.patch(f"/api/appointments/{appt['id']}", json={'status': 'cancelled'}).status_code == 200
        _t.sleep(0.6)
        assert 'ev1' not in state['events']
        assert client.get(f"/api/appointments?calendar_id={cal['id']}").json['appointments'][0]['google_event_id'] == ''
        # manual appointment, then delete -> event deleted
        r = client.post('/api/appointments', json={'calendar_id': cal['id'], 'contact_id': appt['contact_id'], 'start_at': slots[5], 'send_confirmation': False})
        _t.sleep(0.6)
        assert len(state['events']) == 1
        client.delete(f"/api/appointments/{r.json['id']}")
        _t.sleep(0.6)
        assert len(state['events']) == 0
        # expired token -> refresh used
        c = A.db(); c.execute("UPDATE google_connections SET token_expires_at='2000-01-01T00:00:00Z'"); c.commit(); c.close()
        client.get(f'/api/integrations/google/{conn_id}/calendars')
        assert any(u == A.GOOGLE_TOKEN_URL and kw['data']['grant_type'] == 'refresh_token' for m, u, kw in calls)
        # google outage -> booking page still works (fail open)
        A.google_cache_clear()
        A._g_http = lambda *a, **k: (_ for _ in ()).throw(A.requests.ConnectionError('down'))
        assert len(pub.get(f"/api/public/calendars/{cal['slug']}").json['slots']) > 10
        A._g_http = fake
        # disconnect
        assert client.delete(f'/api/integrations/google/{conn_id}').status_code == 200
        assert client.get('/api/integrations').json['google']['connections'] == []
        assert client.get('/api/calendars').json['calendars'][-1]['google_connection_id'] is None
    finally:
        A._g_http = orig
    print('GOOGLE + BULK TESTS PASSED')


def test_sendivo():
    client = A.app.test_client()
    login(client, 'owner@example.com')
    client.post('/api/accounts/switch-back')
    calls = []
    state = {'fail': False}
    class R:
        def __init__(self, code, data):
            self.status_code, self._d = code, data
            self.ok = 200 <= code < 300
            self.content = b'x'
            self.text = json.dumps(data)
        def json(self):
            return self._d
    def fake(method, url, **kw):
        calls.append((method, url, kw))
        auth = kw['headers'].get('Authorization', '')
        if auth != 'Bearer sdk_good':
            return R(401, {'success': False, 'error': {'code': 'INVALID_API_KEY', 'message': 'Invalid or expired API key.'}})
        if url.endswith('/phone-numbers'):
            return R(200, {'success': True, 'data': [{'id': 1, 'phone_number': '+15551112222', 'status': 'active', 'campaign': {'name': 'Roofing'}},
                                                     {'id': 2, 'phone_number': '(555) 333-4444', 'status': 'inactive'}]})
        if url.endswith('/sms') and method == 'POST':
            if state['fail']:
                return R(200, {'success': False, 'error': {'code': 'NO_CAMPAIGN', 'message': 'No approved campaign'}})
            return R(201, {'success': True, 'data': {'message_id': 'sv-msg-%d' % len(calls), 'bulk_id': None, 'status': 'pending', 'segments': 1}})
        if url.endswith('/contacts/opt-out'):
            return R(200, {'success': True, 'data': {'opted_out': True}})
        if url.endswith('/campaigns'):
            return R(200, {'success': True, 'data': [{'id': 1, 'name': 'Marketing Campaign', 'status': 'Carriers Approved', 'brand': {'id': 1, 'name': 'My Brand'}, 'phone_numbers': [{'id': 1}]}]})
        if url.endswith('/delivery-metrics'):
            assert kw['params']['start_date'] and kw['params']['end_date']
            return R(200, {'success': True, 'data': {'sms_sent': 12500, 'delivery_rate': 97.85, 'opt_out_rate': 1.24, 'response_rate': 28.6, 'inbound_sms_received': 3400}})
        raise AssertionError(url)
    orig = A._sendivo_http
    A._sendivo_http = fake
    A.get_sms_provider = REAL_GET_SMS_PROVIDER
    saved = A.db().execute('SELECT twilio_sid, twilio_token, twilio_phone, sms_provider FROM accounts WHERE id=(SELECT account_id FROM users WHERE email=?)', ('owner@example.com',)).fetchone()
    try:
        # key test
        r = client.post('/api/settings/sendivo/test', json={'key': 'sdk_bad'})
        assert r.status_code == 400 and 'Invalid or expired' in r.json['error'], r.json
        r = client.post('/api/settings/sendivo/test', json={'key': 'sdk_good'})
        assert r.status_code == 200 and r.json['numbers'] == [{'phone': '+15551112222', 'label': 'Roofing', 'active': True}, {'phone': '+15553334444', 'label': '', 'active': False}], r.json
        # save & select sendivo (even if twilio is configured, the explicit choice wins)
        assert client.patch('/api/settings', json={'sendivo_from': 'not a phone'}).status_code == 400
        assert client.patch('/api/settings', json={'sms_provider': 'carrier-pigeon'}).status_code == 400
        assert client.patch('/api/settings', json={'twilio_sid': 'AC123', 'twilio_token': 'tok', 'twilio_phone': '+15550009999'}).status_code == 200
        r = client.patch('/api/settings', json={'sendivo_key': 'sdk_good', 'sendivo_from': '555-111-2222', 'sms_provider': 'sendivo'})
        assert r.status_code == 200, r.json
        s = client.get('/api/settings').json
        assert s['sms_provider'] == 'sendivo' and s['sendivo_from'] == '+15551112222' and s['sendivo_key_set'] and 'sdk_good' not in json.dumps(s)
        assert s['sendivo_inbound_webhook'].endswith('/webhooks/sms/sendivo/' + client.get('/api/settings').json['api_key'])
        # saved key used when the field is blank
        assert client.post('/api/settings/sendivo/test', json={'key': ''}).status_code == 200
        # send via sendivo
        calls.clear()
        cid = client.post('/api/contacts', json={'first_name': 'Sendy', 'phone': '5557771234'}).json['id']
        r = client.post(f'/api/contacts/{cid}/sms', json={'body': 'Hi {{contact.first_name}}'})
        assert r.status_code == 200, r.json
        m, url, kw = calls[-1]
        assert m == 'POST' and url == 'https://app.sendivo.io/api/v1/sms' and kw['headers']['Authorization'] == 'Bearer sdk_good'
        assert kw['json'] == {'to': '+15557771234', 'message': 'Hi Sendy', 'from': '+15551112222'}, kw['json']
        # 200 with success:false is a failure, with Sendivo's message
        state['fail'] = True
        r = client.post(f'/api/contacts/{cid}/sms', json={'body': 'again'})
        assert r.status_code >= 400 and 'No approved campaign' in r.json['error'], r.json
        state['fail'] = False
        # switching back to twilio by choice
        client.patch('/api/settings', json={'sms_provider': 'twilio'})
        assert client.get('/api/settings').json['sms_provider'] == 'twilio'
        client.patch('/api/settings', json={'sms_provider': 'sendivo'})
        # inbound webhook
        key = client.get('/api/settings').json['api_key']
        pub = A.app.test_client()
        assert pub.post('/webhooks/sms/sendivo/badkey', json={'from': '+15557771234', 'message': 'x'}).status_code == 404
        r = pub.post(f'/webhooks/sms/sendivo/{key}', json={'event': 'message.received', 'data': {'from': '+15557771234', 'to': '+15551112222', 'message': 'Yes I am interested'}})
        assert r.status_code == 200 and r.json.get('contact_id') == cid, r.json
        th = client.get(f'/api/contacts/{cid}').json['messages']
        assert th[-1]['direction'] == 'inbound' and th[-1]['body'] == 'Yes I am interested'
        r = pub.post(f'/webhooks/sms/sendivo/{key}', json={'event': 'message.delivered', 'data': {'to': '+15557771234', 'from': '+15551112222', 'status': 'delivered'}})
        assert r.json.get('ignored') == 'status event', r.json
        r = pub.post(f'/webhooks/sms/sendivo/{key}', json={'from': '+15551112222', 'text': 'echo'})
        assert r.json.get('ignored') == 'own number'
        r = pub.post(f'/webhooks/sms/sendivo/{key}', data={'From': '5557771234', 'Body': 'STOP'})
        assert r.status_code == 200
        assert client.get(f'/api/contacts/{cid}').json['contact']['dnd'] == 1
        # new contact from inbound
        r = pub.post(f'/webhooks/sms/sendivo/{key}', json={'type': 'inbound', 'contact': {'phone': '+15559990001'}, 'body': 'who is this'})
        assert r.json.get('contact_id'), r.json
        # nested sender object
        assert A.parse_inbound_payload({'message': {'from': {'phone_number': '+15559990002'}, 'text': 'hi'}}) == ('+15559990002', 'hi')
        assert A.inbound_is_status_event({'event': 'sms.status', 'status': 'sent'}) and not A.inbound_is_status_event({'event': 'sms.inbound'})
        # --- documented Sendivo formats ---
        dnd_off = client.patch(f'/api/contacts/{cid}', json={'dnd': 0})
        assert dnd_off.status_code == 200
        calls.clear()
        assert client.post(f'/api/contacts/{cid}/sms', json={'body': 'Track me'}).status_code == 200
        mid = 'sv-msg-1'
        c = A.db(); row = c.execute("SELECT * FROM messages WHERE provider_id=?", (mid,)).fetchone(); c.close()
        assert row and row['status'] == 'sent', mid
        r = pub.post(f'/webhooks/sms/sendivo/{key}', json={'event': 'delivery_status', 'timestamp': '2024-01-01T00:00:00Z', 'data': {'message_id': mid, 'to': '+15557771234', 'from': '+15551112222', 'status': 'delivered', 'status_group': 'DELIVERED', 'status_description': 'Message delivered to handset'}})
        assert r.json.get('updated') is True, r.json
        assert [m for m in client.get(f'/api/contacts/{cid}').json['messages'] if m['provider_id'] == mid][0]['status'] == 'delivered'
        assert client.post(f'/api/contacts/{cid}/sms', json={'body': 'Fail me'}).status_code == 200
        pub.post(f'/webhooks/sms/sendivo/{key}', json={'event': 'delivery_status', 'data': {'message_id': 'sv-msg-2', 'status': 'undelivered', 'status_group': 'UNDELIVERABLE', 'status_description': 'Carrier rejected'}})
        m2 = [m for m in client.get(f'/api/contacts/{cid}').json['messages'] if m['provider_id'] == 'sv-msg-2'][0]
        assert m2['status'] == 'failed' and m2['error'] == 'Carrier rejected', m2
        # workflow that only fires on Positive replies
        wf = client.post('/api/workflows', json={'name': 'Hot leads', 'trigger_type': 'customer_replied', 'trigger_config': {'reply_class': 'positive'}, 'steps': [{'type': 'action', 'action': 'add_tag', 'config': {'tag': 'hot-lead'}}]}).json
        assert client.post(f"/api/workflows/{wf['id']}/publish").status_code == 200 or client.patch(f"/api/workflows/{wf['id']}", json={'status': 'published'}).status_code == 200
        inbound = {'event': 'inbound_message', 'timestamp': '2024-01-01T00:00:00Z', 'data': {'message_id': 'inbound_1', 'from': '+15557771234', 'to': '+15551112222', 'message': 'Not really', 'response_class': 'negative', 'contact': {'id': 123, 'phone_number': '+15557771234'}, 'conversation_id': 456}}
        assert pub.post(f'/webhooks/sms/sendivo/{key}', json=inbound).json['contact_id'] == cid
        time.sleep(0.3); A.process_due_enrollments() if hasattr(A, 'process_due_enrollments') else None
        tags = lambda: [x['name'] for x in client.get(f'/api/contacts/{cid}').json['contact'].get('tags', [])] if isinstance(client.get(f'/api/contacts/{cid}').json['contact'].get('tags'), list) else client.get(f'/api/contacts/{cid}').json['contact'].get('tags', '')
        assert 'negative reply' in str(tags()) and 'hot-lead' not in str(tags()), tags()
        inbound['data'].update(message='Yes call me', response_class='interested', message_id='inbound_2')
        pub.post(f'/webhooks/sms/sendivo/{key}', json=inbound)
        for _ in range(30):
            if 'hot-lead' in str(tags()):
                break
            time.sleep(0.2)
        assert 'positive reply' in str(tags()) and 'hot-lead' in str(tags()), tags()
        last_in = [m for m in client.get(f'/api/contacts/{cid}').json['messages'] if m['direction'] == 'inbound'][-1]
        assert last_in['reply_class'] == 'positive' and last_in['body'] == 'Yes call me'
        # MMS with no caption
        inbound['data'].update(message='', message_type='mms', response_class='unknown', media=[{'url': 'https://sendivo.example/p.jpg', 'content_type': 'image/jpeg'}])
        pub.post(f'/webhooks/sms/sendivo/{key}', json=inbound)
        last_in = [m for m in client.get(f'/api/contacts/{cid}').json['messages'] if m['direction'] == 'inbound'][-1]
        assert last_in['body'] == '📷 Photo' and json.loads(last_in['media']) == ['https://sendivo.example/p.jpg'], last_in
        # signature verification once a signing secret is saved
        client.patch('/api/settings', json={'sendivo_webhook_secret': 'whsec_test'})
        assert client.get('/api/settings').json['sendivo_secret_set'] and 'whsec_test' not in json.dumps(client.get('/api/settings').json)
        raw = json.dumps({'event': 'inbound_message', 'data': {'from': '+15557771234', 'message': 'signed'}})
        assert pub.post(f'/webhooks/sms/sendivo/{key}', data=raw, content_type='application/json').status_code == 403
        import hmac as _h, hashlib as _hl
        ts = '1700000000'
        sig = _h.new(b'whsec_test', (ts + '.' + raw).encode(), _hl.sha256).hexdigest()
        r = pub.post(f'/webhooks/sms/sendivo/{key}', data=raw, content_type='application/json', headers={'X-Sendivo-Timestamp': ts, 'X-Sendivo-Signature': 'sha256=' + sig, 'X-Sendivo-Event': 'inbound_message'})
        assert r.status_code == 200 and r.json.get('contact_id') == cid, r.json
        assert pub.post(f'/webhooks/sms/sendivo/{key}', data=raw, content_type='application/json', headers={'X-Sendivo-Timestamp': ts, 'X-Sendivo-Signature': 'sha256=' + '0' * 64}).status_code == 403
        client.patch('/api/settings', json={'sendivo_webhook_secret': '__clear__'})
        # opt-out reply class -> DND + synced to Sendivo
        calls.clear()
        inbound['data'].update(message='please remove me', response_class='optout', media=[])
        pub.post(f'/webhooks/sms/sendivo/{key}', json=inbound)
        assert client.get(f'/api/contacts/{cid}').json['contact']['dnd'] == 1
        # manual DND sync
        cid2 = client.post('/api/contacts', json={'first_name': 'Sync', 'phone': '5550001111'}).json['id']
        client.patch(f'/api/contacts/{cid2}', json={'dnd': 1})
        for _ in range(30):
            if any(u.endswith('/contacts/opt-out') and k['json'] == {'phone_number': '+15550001111'} for _, u, k in calls):
                break
            time.sleep(0.1)
        assert any(u.endswith('/contacts/opt-out') and k['json'] == {'phone_number': '+15550001111'} for _, u, k in calls), calls
        client.patch('/api/settings', json={'sendivo_optout_sync': 0})
        calls.clear()
        cid3 = client.post('/api/contacts', json={'first_name': 'NoSync', 'phone': '5550002222'}).json['id']
        client.patch(f'/api/contacts/{cid3}', json={'dnd': 1}); time.sleep(0.4)
        assert not any(u.endswith('/contacts/opt-out') for _, u, k in calls)
        client.patch('/api/settings', json={'sendivo_optout_sync': 1})
        # account overview
        ov = client.get('/api/settings/sendivo/overview').json
        assert ov['metrics']['delivery_rate'] == 97.85 and ov['campaigns'][0]['status'] == 'Carriers Approved' and ov['numbers'][0]['phone'] == '+15551112222', ov
        # merge field location.phone uses the sendivo number when no business phone
        r = client.post('/api/merge-fields/preview', json={'text': '{{location.phone}}'}).json
        assert r['rendered'] in ('+15551112222', '(555) 111-2222'), r
    finally:
        A._sendivo_http = orig
        A.get_sms_provider = lambda account: FakeSMS()
        c = A.db()
        c.execute("UPDATE accounts SET sendivo_key='', sendivo_from='', sms_provider=?, twilio_sid=?, twilio_token=?, twilio_phone=? WHERE id=(SELECT account_id FROM users WHERE email='owner@example.com')",
                  (saved['sms_provider'] or '', saved['twilio_sid'] or '', saved['twilio_token'] or '', saved['twilio_phone'] or ''))
        c.commit(); c.close()
    print('SENDIVO TESTS PASSED')


def test_email_connect():
    import smtplib
    client = A.app.test_client()
    login(client, 'owner@example.com')
    client.post('/api/accounts/switch-back')
    sent, state = [], {'auth_fail': False}
    class FakeSMTP:
        def send_message(self, msg):
            sent.append(msg)
        def quit(self):
            pass
    def fake_smtp(cfg):
        if state['auth_fail']:
            raise smtplib.SMTPAuthenticationError(535, b'5.7.8 Username and Password not accepted')
        assert cfg['host'] == 'smtp.gmail.com' and cfg['user'] == 'me@biz.com' and cfg['password'] == 'abcd efgh ijkl mnop' and cfg['security'] == 'starttls'
        return FakeSMTP()
    inbox = {}
    class FakeIMAP:
        untagged_responses = {'UIDVALIDITY': [b'777']}
        def select(self, box, readonly=True):
            return 'OK', [b'1']
        def uid(self, cmd, *args):
            if cmd == 'search':
                return 'OK', [' '.join(str(u) for u in sorted(inbox)).encode()]
            return 'OK', [(b'%s (BODY[] {1}' % args[0].encode(), inbox[int(args[0])]), b')']
        def logout(self):
            pass
    o_smtp, o_imap = A._smtp_http, A._imap_http
    A._smtp_http, A._imap_http = fake_smtp, lambda cfg: FakeIMAP()
    try:
        assert client.post('/api/settings/email/test', json={}).status_code == 400  # nothing connected yet
        assert client.patch('/api/settings', json={'smtp_port': 'abc'}).status_code == 400
        assert client.patch('/api/settings', json={'email_from_address': 'nope'}).status_code == 400
        assert client.patch('/api/settings', json={'smtp_security': 'magic'}).status_code == 400
        assert client.patch('/api/settings', json={'smtp_host': 'bad host!'}).status_code == 400
        r = client.patch('/api/settings', json={'email_provider': 'smtp', 'email_preset': 'gmail', 'email_from_name': 'Biz Co', 'email_from_address': 'Me@Biz.com',
                                                'smtp_user': 'me@biz.com', 'smtp_pass': 'abcd efgh ijkl mnop', 'smtp_host': 'smtp.gmail.com', 'smtp_port': '587',
                                                'smtp_security': 'starttls', 'email_daily_limit': '0', 'imap_enabled': 1, 'imap_host': 'imap.gmail.com', 'imap_port': 993})
        assert r.status_code == 200, r.json
        s = client.get('/api/settings').json
        assert s['email_provider'] == 'smtp' and s['email_from_address'] == 'me@biz.com' and s['smtp_pass_set'] and 'abcd efgh' not in json.dumps(s)
        t1 = client.post('/api/settings/email/test', json={}).json
        assert t1 == {'smtp': 'ok', 'imap': 'ok'}, t1
        t2 = client.post('/api/settings/email/test', json={'to': 'owner@example.com'}).json
        assert t2['smtp'] == 'ok' and sent[-1]['To'] == 'owner@example.com' and 'me@biz.com' in sent[-1]['From']
        state['auth_fail'] = True
        t3 = client.post('/api/settings/email/test', json={}).json
        assert 'App Password' in t3['smtp'], t3
        state['auth_fail'] = False
        # sending to a contact goes through the account's server
        sent.clear()
        cid = client.post('/api/contacts', json={'first_name': 'Erin', 'email': 'Erin@Client.com'}).json['id']
        r = client.post(f'/api/contacts/{cid}/email', json={'subject': 'Hi {{contact.first_name}}', 'body': 'Quick question'})
        assert r.status_code == 200, r.json
        msg = sent[-1]
        assert msg['Subject'] == 'Hi Erin' and msg['From'] == 'Biz Co <me@biz.com>' and msg['List-Unsubscribe']
        out = [m for m in client.get(f'/api/contacts/{cid}').json['messages'] if m['channel'] == 'email'][-1]
        assert out['provider_id'] == msg['Message-ID'] and out['status'] == 'sent'
        # daily limit: allow exactly one more today, then defer
        acct = A.db().execute("SELECT * FROM accounts WHERE email_from_address='me@biz.com'").fetchone()
        _c = A.db(); n_today = A.emails_sent_today(_c, acct['id']); _c.close()
        assert n_today >= 1
        client.patch('/api/settings', json={'email_daily_limit': n_today + 1})
        assert client.post(f'/api/contacts/{cid}/email', json={'subject': 'two', 'body': 'x'}).status_code == 200
        acct = A.db().execute("SELECT * FROM accounts WHERE email_from_address='me@biz.com'").fetchone()
        res = A.deliver_email(acct, cid, 'three', 'x')
        assert res.get('deferred') and 'limit' in res['error'], res
        # replies over IMAP: first check only sets the starting point
        inbox[1] = b'From: Old <old@x.com>\r\nSubject: old\r\nMessage-ID: <old@x>\r\n\r\nold mail'
        r = client.post('/api/settings/email/check-replies').json
        assert r['ok'] and r.get('started'), r
        reply = ('From: Erin <erin@client.com>\r\nTo: me@biz.com\r\nSubject: Re: Hi Erin\r\nMessage-ID: <r1@client.com>\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n'
                 'Yes, let\'s talk tomorrow.\r\n\r\nOn Mon, Jan 1, 2026 at 9:00 AM Biz Co <me@biz.com> wrote:\r\n> Quick question\r\n').encode()
        inbox[2] = reply
        inbox[3] = b'From: Stranger <who@else.com>\r\nSubject: spam\r\nMessage-ID: <s@x>\r\n\r\nbuy now'
        bcid = client.post('/api/contacts', json={'first_name': 'Gone', 'email': 'gone@nowhere.com'}).json['id']
        inbox[4] = (b'From: Mail Delivery Subsystem <mailer-daemon@googlemail.com>\r\nSubject: Delivery Status Notification (Failure)\r\nMessage-ID: <b@x>\r\n'
                    b'Content-Type: text/plain\r\n\r\nAddress not found\r\nFinal-Recipient: rfc822; gone@nowhere.com\r\nAction: failed\r\n')
        r = client.post('/api/settings/email/check-replies').json
        assert r == {'ok': True, 'imported': 1, 'bounces': 1, 'checked': 3}, r
        msgs = client.get(f'/api/contacts/{cid}').json['messages']
        rin = [m for m in msgs if m['direction'] == 'inbound' and m['channel'] == 'email']
        assert len(rin) == 1 and rin[0]['body'] == "Yes, let's talk tomorrow." and rin[0]['subject'] == 'Re: Hi Erin', rin
        assert client.get(f'/api/contacts/{bcid}').json['contact']['email_dnd'] == 1
        r = client.post('/api/settings/email/check-replies').json
        assert r['imported'] == 0 and r['checked'] == 0, r  # nothing new, no duplicates
        assert client.get('/api/settings').json['imap_status'].startswith('ok')
        # changing mailbox resets the starting point
        client.patch('/api/settings', json={'imap_host': 'imap.other.com'})
        assert A.db().execute("SELECT imap_last_uid FROM accounts WHERE email_from_address='me@biz.com'").fetchone()[0] == 0
        # html-only reply parsing
        import email as _e
        from email import policy as _p
        hm = _e.message_from_bytes(b'From: a@b.com\r\nContent-Type: text/html\r\n\r\n<div>Sounds <b>good</b></div><br><div class="gmail_quote">On Tue wrote:</div>', policy=_p.default)
        assert A.email_text_part(hm).startswith('Sounds good'), A.email_text_part(hm)
        # SSRF guard
        for bad in ('127.0.0.1', 'localhost', '10.0.0.5', '169.254.169.254'):
            try:
                A._public_host_ok(bad)
                raise AssertionError(bad)
            except ValueError:
                pass
        # disconnect -> back to system mail
        client.patch('/api/settings', json={'email_provider': '', 'imap_enabled': 0})
        acct = A.db().execute("SELECT * FROM accounts WHERE email_from_address='me@biz.com'").fetchone()
        assert A.account_smtp(acct) is None
    finally:
        A._smtp_http, A._imap_http = o_smtp, o_imap
        c = A.db()
        c.execute("UPDATE accounts SET email_provider='', imap_enabled=0, email_daily_limit=0 WHERE email_from_address='me@biz.com'")
        c.commit(); c.close()
    print('EMAIL CONNECT TESTS PASSED')


def test_growth_features():
    import re as _re
    from datetime import datetime as _dt, timezone as _tz
    client = A.app.test_client()
    login(client, 'owner@example.com')
    client.post('/api/accounts/switch-back')
    BR = {'User-Agent': 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148'}
    # --- spintax ---
    for _ in range(20):
        assert A.spin('{Hi|Hey|Hello} there') in ('Hi there', 'Hey there', 'Hello there')
        assert A.spin('{a|{b|c}}') in ('a', 'b', 'c')
    assert A.spin('no {spin} here') == 'no {spin} here'
    assert A.render_merge('{{contact.first_name|there}}', {}) == 'there'
    assert A.render_merge('{Hi|Hi} {{contact.first_name}}', {'contact.first_name': 'Al'}) == 'Hi Al'
    # --- quiet hours ---
    acct = {'quiet_hours_enabled': 1, 'timezone': 'America/New_York', 'quiet_start': '09:00', 'quiet_end': '20:00', 'quiet_days': '012345'}
    U = lambda *a: _dt(*a, tzinfo=_tz.utc)
    assert A.sms_quiet_resume(acct, U(2026, 11, 30, 15, 0)) is None                         # Mon 10:00 ET
    assert A.sms_quiet_resume(acct, U(2026, 11, 30, 2, 0)) == U(2026, 11, 30, 14, 0)        # Sun 21:00 ET -> Mon 9:00 ET
    assert A.sms_quiet_resume(acct, U(2026, 12, 6, 2, 30)) == U(2026, 12, 7, 14, 0)         # Sat 21:30 ET, no Sundays -> Mon
    assert A.sms_quiet_resume(dict(acct, quiet_hours_enabled=0), U(2026, 11, 30, 2, 0)) is None
    night = dict(acct, quiet_start='22:00', quiet_end='06:00', quiet_days='0123456')
    assert A.sms_quiet_resume(night, U(2026, 12, 1, 4, 0)) is None                           # 23:00 ET
    assert A.sms_quiet_resume(night, U(2026, 12, 1, 10, 0)) is None                          # 05:00 ET (yesterday's window)
    assert A.sms_quiet_resume(night, U(2026, 12, 1, 17, 0)) == U(2026, 12, 2, 3, 0)          # 12:00 ET -> 22:00 ET
    assert client.patch('/api/settings', json={'quiet_start': '25:00'}).status_code == 400
    assert client.patch('/api/settings', json={'quiet_days': 'x'}).status_code == 400
    # --- trigger links ---
    assert client.post('/api/trigger-links', json={'name': 'Bad', 'url': 'not a url'}).status_code == 400
    r = client.post('/api/trigger-links', json={'name': 'Book a Call', 'url': 'https://cal.example.com/book'})
    assert r.status_code == 201 and r.json['token'] == '{{trigger_link.book_a_call}}', r.json
    lid = r.json['id']
    r2 = client.post('/api/trigger-links', json={'name': 'Book a call', 'url': 'https://cal.example.com/b2'}).json
    assert r2['slug'] == 'book_a_call_2'
    groups = client.get('/api/merge-fields').json['groups']
    assert any(g['label'] == 'Trigger Links' and any(f['token'] == '{{trigger_link.book_a_call}}' for f in g['fields']) for g in groups)
    wf = client.post('/api/workflows', json={'name': 'Clicked', 'trigger_type': 'trigger_link_clicked', 'trigger_config': {'link_id': lid}, 'status': 'published',
                                               'steps': [{'action': 'add_tag', 'config': {'tag': 'clicked-book'}}]}).json
    if client.get(f"/api/workflows/{wf['id']}").json['workflow']['status'] != 'published':
        client.patch(f"/api/workflows/{wf['id']}", json={'status': 'published'})
    cid = client.post('/api/contacts', json={'first_name': 'Lina', 'phone': '5552223333', 'email': 'lina@example.com'}).json['id']
    SENT.clear()
    r = client.post(f'/api/contacts/{cid}/sms', json={'body': '{Hi|Hey} {{contact.first_name}}, grab a time: {{trigger_link.book_a_call}}'})
    assert r.status_code == 200, r.json
    body = SENT[-1][1]
    assert _re.match(r'^(Hi|Hey) Lina, grab a time: http://\S+/l/\w+$', body), body
    code = _re.search(r'/l/(\w+)', body).group(1)
    pub = A.app.test_client()
    assert pub.get(f'/l/{code}', headers={'User-Agent': 'facebookexternalhit/1.1 Facebot Twitterbot/1.0'}).status_code == 302  # iMessage preview
    assert pub.head(f'/l/{code}', headers=BR).status_code == 302
    links = client.get('/api/trigger-links').json['links']
    assert [l for l in links if l['id'] == lid][0]['clicks'] == 0, 'bot/HEAD must not count'
    r = pub.get(f'/l/{code}', headers=BR)
    assert r.status_code == 302 and r.headers['Location'] == 'https://cal.example.com/book'
    pub.get(f'/l/{code}', headers=BR)
    drain_workflows()
    for _ in range(30):
        if 'clicked-book' in json.dumps(client.get(f'/api/contacts/{cid}').json['contact']):
            break
        time.sleep(0.1); drain_workflows()
    lk = [l for l in client.get('/api/trigger-links').json['links'] if l['id'] == lid][0]
    assert lk['clicks'] == 2 and lk['contacts'] == 1, lk
    cd = client.get(f'/api/contacts/{cid}').json
    assert 'clicked-book' in json.dumps(cd['contact']), cd['contact']
    assert any(a['type'] == 'link_click' for a in cd['activity']), 'click logged once'
    assert sum(1 for a in cd['activity'] if a['type'] == 'link_click') == 1
    enr = A.db().execute('SELECT COUNT(*) FROM workflow_enrollments WHERE workflow_id=? AND contact_id=?', (wf['id'], cid)).fetchone()[0]
    assert enr == 1, enr
    # editing the URL updates already-sent links
    client.patch(f'/api/trigger-links/{lid}', json={'url': 'https://cal.example.com/new'})
    assert pub.get(f'/l/{code}', headers=BR).headers['Location'] == 'https://cal.example.com/new'
    assert pub.get('/l/doesnotexist').status_code == 404
    # --- email: auto link tracking + reply threading from Conversations ---
    sent = []
    class FakeSMTP:
        def send_message(self, msg):
            sent.append(msg)
        def quit(self):
            pass
    def part(msg, kind):
        for p in msg.walk():
            if p.get_content_type() == f'text/{kind}':
                return p.get_payload(decode=True).decode('utf-8')
        return ''
    o_smtp = A._smtp_http
    A._smtp_http = lambda cfg: FakeSMTP()
    try:
        client.patch('/api/settings', json={'email_provider': 'smtp', 'smtp_host': 'smtp.example.com', 'smtp_user': 'me@biz.com', 'smtp_pass': 'pw',
                                            'email_from_address': 'me@biz.com', 'email_daily_limit': 0, 'imap_enabled': 0, 'track_email_clicks': 1})
        r = client.post(f'/api/contacts/{cid}/email', json={'subject': 'Info', 'body': 'See https://example.com/pricing?a=1 for details.'})
        assert r.status_code == 200, r.json
        plain = part(sent[-1], 'plain')
        html = part(sent[-1], 'html')
        assert '/l/' in plain and 'example.com/pricing' not in plain and 'Unsubscribe' in plain, plain
        assert 'href="http' in html and '/l/' in html
        ecode = _re.search(r'/l/(\w+)', plain).group(1)
        assert pub.get(f'/l/{ecode}', headers=BR).headers['Location'] == 'https://example.com/pricing?a=1'
        client.patch('/api/settings', json={'track_email_clicks': 0})
        _r = client.post(f'/api/contacts/{cid}/email', json={'subject': 'Info2', 'body': 'See https://example.com/x'})
        assert _r.status_code == 200 and sent[-1]['Subject'] == 'Info2', (_r.json, sent[-1]['Subject'])
        assert 'https://example.com/x' in part(sent[-1], 'plain'), (part(sent[-1], 'plain'), client.get('/api/settings').json['track_email_clicks'])
        client.patch('/api/settings', json={'track_email_clicks': 1})
        first_id = sent[-1]['Message-ID']
        conv = [cv for cv in client.get('/api/conversations').json['conversations'] if cv['contact_id'] == cid][0]
        r = client.post(f"/api/conversations/{conv['id']}/reply", json={'body': 'Following up on this', 'channel': 'email'})
        assert r.status_code == 200, r.json
        m = sent[-1]
        assert m['Subject'] == 'Re: Info2' and m['In-Reply-To'] == first_id and m['References'] == first_id, (m['Subject'], m['In-Reply-To'])
        assert 'Unsubscribe' not in part(m, 'plain'), 'no footer on 1:1 replies'
        assert client.post(f"/api/conversations/{conv['id']}/reply", json={'body': 'sms still works'}).status_code == 200
        assert SENT[-1][1] == 'sms still works'
    finally:
        A._smtp_http = o_smtp
        client.patch('/api/settings', json={'email_provider': ''})
    # --- customer replied channel filter ---
    wf2 = client.post('/api/workflows', json={'name': 'Email replies', 'trigger_type': 'customer_replied', 'trigger_config': {'channel': 'email'}, 'status': 'published',
                                                'steps': [{'action': 'add_tag', 'config': {'tag': 'email-replier'}}]}).json
    if client.get(f"/api/workflows/{wf2['id']}").json['workflow']['status'] != 'published':
        client.patch(f"/api/workflows/{wf2['id']}", json={'status': 'published'})
    acct_row = A.db().execute("SELECT * FROM accounts WHERE id=(SELECT account_id FROM users WHERE email='owner@example.com')").fetchone()
    A.handle_inbound_sms(acct_row, '+15552223333', 'sms reply')
    drain_workflows()
    assert 'email-replier' not in json.dumps(client.get(f'/api/contacts/{cid}').json['contact'])
    A.trigger_workflows('customer_replied', cid, acct_row['id'], {'body': 'email reply', 'channel': 'email'})
    for _ in range(50):  # the new enrollment runs on a background thread
        drain_workflows()
        if 'email-replier' in json.dumps(client.get(f'/api/contacts/{cid}').json['contact']):
            break
        time.sleep(0.1)
    assert 'email-replier' in json.dumps(client.get(f'/api/contacts/{cid}').json['contact'])
    # --- quiet hours hold campaigns and workflow texts ---
    try:
        from zoneinfo import ZoneInfo
        now_local = _dt.now(ZoneInfo(acct_row['timezone'] or 'America/New_York'))
        closed_day = str((now_local.weekday() + 1) % 7)  # only tomorrow allowed -> closed right now
        client.patch('/api/settings', json={'quiet_hours_enabled': 1, 'quiet_start': '00:00', 'quiet_end': '23:59', 'quiet_days': closed_day})
        client.patch(f'/api/contacts/{cid}', json={'tags': ['quiet-test']})
        r = client.post('/api/campaigns', json={'name': 'Quiet', 'message': 'hello', 'audience': {'type': 'tag', 'tag': 'quiet-test'}})
        camp = r.json['id']
        SENT.clear()
        client.post(f'/api/campaigns/{camp}/send')
        run_workers()
        a = client.get(f'/api/campaigns/{camp}/analytics').json
        assert a['sent'] == 0 and a['pending'] == 1 and SENT == [], (a, SENT)
        nb = A.db().execute('SELECT next_batch_at FROM campaigns WHERE id=?', (camp,)).fetchone()[0]
        assert nb and A.parse_iso(nb) > A.now_dt(), nb
        wf3 = client.post('/api/workflows', json={'name': 'Q', 'trigger_type': 'manual', 'status': 'published', 'steps': [{'action': 'send_sms', 'config': {'message': 'later'}}]}).json
        if client.get(f"/api/workflows/{wf3['id']}").json['workflow']['status'] != 'published':
            client.patch(f"/api/workflows/{wf3['id']}", json={'status': 'published'})
        assert client.post('/api/contacts/bulk', json={'action': 'add_to_workflow', 'workflow_id': wf3['id'], 'contact_ids': [cid]}).status_code == 200
        drain_workflows()
        assert SENT == [], SENT
        e = A.db().execute('SELECT * FROM workflow_enrollments WHERE workflow_id=? AND contact_id=?', (wf3['id'], cid)).fetchone()
        assert e and e['status'] == 'active' and e['current_step'] == 0 and e['next_run_at'], dict(e) if e else None
        # window opens -> sends
        client.patch('/api/settings', json={'quiet_hours_enabled': 0})
        c = A.db(); c.execute("UPDATE workflow_enrollments SET next_run_at=? WHERE id=?", (A.now_iso(), e['id'])); c.execute("UPDATE campaigns SET next_batch_at='' WHERE id=?", (camp,)); c.commit(); c.close()
        drain_workflows(); run_workers()
        assert ('+15552223333', 'later') in SENT and ('+15552223333', 'hello') in SENT, SENT
    finally:
        client.patch('/api/settings', json={'quiet_hours_enabled': 0, 'quiet_days': '0123456'})
    # --- dashboard + campaign click stats ---
    st = client.get('/api/stats').json
    for k in ('sms_30d', 'email_30d', 'replied_contacts_30d', 'reply_rate_30d', 'clicks_30d'):
        assert k in st, k
    assert st['clicks_30d'] >= 2
    assert 'clicked' in client.get('/api/campaigns').json['campaigns'][0]
    # on/off switches really turn off (regression: 0 was treated as 'unset')
    client.patch('/api/settings', json={'sendivo_reply_tags': 0})
    acct_row = A.db().execute("SELECT * FROM accounts WHERE id=(SELECT account_id FROM users WHERE email='owner@example.com')").fetchone()
    A.handle_inbound_sms(acct_row, '+15552223333', 'who is this', reply_class='question')
    assert 'question' not in [t2['name'] if isinstance(t2, dict) else t2 for t2 in (client.get(f'/api/contacts/{cid}').json['contact'].get('tags') or [])], 'reply tags disabled'
    client.patch('/api/settings', json={'sendivo_reply_tags': 1})
    print('GROWTH FEATURE TESTS PASSED')


def test_v4_features():
    import re as _re
    client = A.app.test_client()
    login(client, 'owner@example.com')
    client.post('/api/accounts/switch-back')
    aid = A.db().execute("SELECT account_id FROM users WHERE email='owner@example.com'").fetchone()[0]
    pub = A.app.test_client()
    BR = {'User-Agent': 'Mozilla/5.0 (iPhone) AppleWebKit Mobile Safari'}
    # --- Sites: template site (no AI) ---
    r = client.post('/api/sites', json={'name': 'Waters Tree', 'business': 'Waters Tree Service', 'industry': 'tree service', 'city': 'Tulsa',
                                        'services': 'Tree removal, Trimming, Stump grinding', 'phone': '(918) 555-0100'})
    assert r.status_code == 201, r.json
    site = r.json['site']
    assert [p['path'] for p in site['pages']] == ['', 'services', 'about', 'contact'] and site['status'] == 'draft'
    assert pub.get(f"/s/{site['slug']}").status_code == 404, 'drafts are private'
    lst = client.get('/api/sites').json
    assert 'hero' in lst['block_types'] and lst['sites'][0]['id'] == site['id']
    client.patch(f"/api/sites/{site['id']}", json={'status': 'published'})
    h = pub.get(f"/s/{site['slug']}", headers=BR)
    html = h.get_data(as_text=True)
    assert h.status_code == 200 and 'Waters Tree Service' in html and 'Tree removal' in html and 'tel:9185550100' in html, html[:500]
    assert "default-src 'self'" in h.headers['Content-Security-Policy']
    assert f'data-key="{site["settings"]["form_key"]}"' in html and '/widget/' in html
    assert pub.get(f"/s/{site['slug']}/services", headers=BR).status_code == 200
    assert pub.get(f"/s/{site['slug']}/nope").status_code == 404
    home = site['pages'][0]
    # XSS-proofing: text escaped, javascript: links dropped
    client.patch(f"/api/sites/{site['id']}/pages/{home['id']}", json={'blocks': [
        {'type': 'hero', 'headline': '<script>alert(1)</script>', 'button_text': 'Go', 'button_link': 'javascript:alert(1)', 'image': 'javascript:x'},
        {'type': 'bogus', 'x': 1}, {'type': 'cta', 'headline': 'Call', 'button_text': 'Call', 'button_link': '/contact'}]})
    html = pub.get(f"/s/{site['slug']}", headers=BR).get_data(as_text=True)
    assert '<script>alert(1)' not in html and '&lt;script&gt;' in html and 'javascript:' not in html
    assert f"/s/{site['slug']}/contact" in html, 'relative links resolve inside the site'
    g2 = client.get(f"/api/sites/{site['id']}").json['site']
    assert [b['type'] for b in g2['pages'][0]['blocks']] == ['hero', 'cta'] and g2['views'] >= 3
    # live preview of unsaved edits
    pv = client.post(f"/api/sites/{site['id']}/render", json={'page_id': home['id'], 'blocks': [{'type': 'text', 'title': 'Preview me', 'body': 'x'}], 'theme': {'color': '#ff0000', 'font': 'Poppins'}})
    assert pv.status_code == 200 and 'Preview me' in pv.get_data(as_text=True) and '#ff0000' in pv.get_data(as_text=True)
    # pages + slug
    np_ = client.post(f"/api/sites/{site['id']}/pages", json={'title': 'Gallery'}).json
    assert np_['path'] == 'gallery'
    assert client.delete(f"/api/sites/{site['id']}/pages/{home['id']}").status_code == 400
    assert client.delete(f"/api/sites/{site['id']}/pages/{np_['id']}").status_code == 200
    other = client.post('/api/sites', json={'name': 'Other', 'kind': 'funnel'}).json['site']
    assert [p['path'] for p in other['pages']] == ['', 'thank-you']
    assert client.patch(f"/api/sites/{other['id']}", json={'slug': site['slug']}).status_code == 400
    # lead from the site's form lands in the CRM and counts on the site
    fr = pub.post(f"/api/forms/{site['settings']['form_key']}/submit", json={'first_name': 'Web', 'phone': '5554440000', 'tags': 'website lead', 'source': 'website'})
    assert fr.status_code == 200, fr.json
    assert client.get(f"/api/sites/{site['id']}").json['site']['leads'] == 1
    # --- AI site generation (platform key, faked HTTP) ---
    calls = []
    def fake_ai(provider, key, model, system, user, max_tokens, json_mode):
        calls.append((provider, key, model))
        if 'rewritten block' in system:
            return '{"type":"hero","headline":"Rewritten headline"}', ''
        return '```json\n{"theme":{"color":"#16a34a","font":"Poppins"},"pages":[{"title":"Home","path":"","blocks":[{"type":"hero","headline":"AI Headline","button_text":"Quote","button_link":"#quote"},{"type":"form","id":"quote","title":"Free quote"}]},{"title":"About Us","path":"about","blocks":[{"type":"text","title":"Story","body":"..."}]}]}\n```', ''
    o_ai = A._ai_http
    A._ai_http = fake_ai
    try:
        assert client.post('/api/sites', json={'name': 'NoKey', 'use_ai': True}).json['ai_note'].startswith('No AI key')
        assert client.patch('/api/admin/ai', json={'provider': 'anthropic', 'key': 'sk-ant-test'}).status_code == 200
        assert client.get('/api/admin/ai').json['key_set'] is True
        r = client.post('/api/sites', json={'name': 'AI Site', 'use_ai': True, 'business': 'Acme Roofing'})
        s3 = r.json['site']
        assert r.json['used_ai'] and s3['theme'] == {'color': '#16a34a', 'font': 'Poppins', 'logo': '', 'dark': False}, r.json
        assert s3['pages'][0]['blocks'][0]['headline'] == 'AI Headline' and s3['pages'][1]['path'] == 'about'
        assert calls[-1][:2] == ('anthropic', 'sk-ant-test')
        rb = client.post(f"/api/sites/{s3['id']}/ai-block", json={'block': s3['pages'][0]['blocks'][0], 'instruction': 'punchier'}).json
        assert rb['block']['headline'] == 'Rewritten headline' and rb['block']['id'] == s3['pages'][0]['blocks'][0]['id']
        assert A.db().execute('SELECT COUNT(*) FROM ai_usage WHERE account_id=? AND platform_key=1', (aid,)).fetchone()[0] >= 2
    finally:
        A._ai_http = o_ai
        client.patch('/api/admin/ai', json={'clear_key': True})
    # --- uploads ---
    import io as _io
    png = b'\x89PNG\r\n\x1a\n' + b'0' * 100
    up = client.post('/api/uploads', data={'file': (_io.BytesIO(png), 'logo.png')}, content_type='multipart/form-data')
    assert up.status_code == 201, up.json
    m = pub.get('/media/' + up.json['url'].rsplit('/', 1)[1])
    assert m.status_code == 200 and m.mimetype == 'image/png' and m.data == png
    bad = client.post('/api/uploads', data={'file': (_io.BytesIO(b'<svg onload=alert(1)>'), 'x.svg')}, content_type='multipart/form-data')
    assert bad.status_code == 400
    # --- web chat widget ---
    key = _re.search(r'/widget/([\w-]+)\.js', pub.get(f"/s/{site['slug']}", headers=BR).get_data(as_text=True)).group(1)
    wj = pub.get(f'/widget/{key}.js')
    assert wj.status_code == 200 and 'kc-b' in wj.get_data(as_text=True) and '/api/public/chat/' in wj.get_data(as_text=True)
    SENT.clear()
    A._public_hits.clear()
    r = pub.post(f'/api/public/chat/{key}', json={'name': 'Chat Person', 'phone': '555-777-1212', 'message': 'Do you do stump grinding?'})
    assert r.status_code == 200, r.json
    for _ in range(30):
        if SENT: break
        time.sleep(0.1)
    assert SENT and SENT[-1][0] == '+15557771212' and 'thanks for reaching out' in SENT[-1][1], SENT
    ccid = A.db().execute("SELECT id FROM contacts WHERE account_id=? AND phone='+15557771212'", (aid,)).fetchone()[0]
    conv = [cv for cv in client.get('/api/conversations').json['conversations'] if cv['contact_id'] == ccid][0]
    msgs = client.get(f"/api/conversations/{conv['id']}").json['messages']
    assert any(m['channel'] == 'webchat' and m['body'] == 'Do you do stump grinding?' for m in msgs)
    assert pub.post('/api/public/chat/nope', json={'phone': '5551112222', 'message': 'x'}).status_code == 404
    for _ in range(6):
        pub.post(f'/api/public/chat/{key}', json={'phone': '5551112222', 'message': 'spam'})
    assert pub.post(f'/api/public/chat/{key}', json={'phone': '5551112222', 'message': 'spam'}).status_code == 429
    A._public_hits.clear()
    # --- reputation ---
    assert client.patch('/api/settings', json={'review_link': 'not-a-url'}).status_code == 400
    client.patch('/api/settings', json={'review_link': 'https://g.page/r/waters/review', 'review_threshold': 4})
    wf = client.post('/api/workflows', json={'name': 'Unhappy', 'trigger_type': 'review_submitted', 'trigger_config': {'sentiment': 'negative'}, 'status': 'published',
                                               'steps': [{'action': 'add_tag', 'config': {'tag': 'call-them-now'}}]}).json
    if client.get(f"/api/workflows/{wf['id']}").json['workflow']['status'] != 'published':
        client.patch(f"/api/workflows/{wf['id']}", json={'status': 'published'})
    SENT.clear()
    assert client.post('/api/contacts/bulk', json={'action': 'send_review_request', 'contact_ids': [ccid]}).status_code == 200
    for _ in range(30):
        if SENT: break
        time.sleep(0.1)
    code = _re.search(r'/r/([\w-]+)', SENT[-1][1]).group(1)
    assert 'Chat' in SENT[-1][1] or 'there' in SENT[-1][1]
    assert pub.get(f'/r/{code}', headers=BR).status_code == 200
    rr = pub.post(f'/r/{code}', json={'rating': 5}).json
    assert rr['redirect'] == 'https://g.page/r/waters/review'
    # unhappy path via workflow action
    wf2 = client.post('/api/workflows', json={'name': 'Ask review', 'trigger_type': 'manual', 'status': 'published', 'steps': [{'action': 'send_review_request', 'config': {}}]}).json
    if client.get(f"/api/workflows/{wf2['id']}").json['workflow']['status'] != 'published':
        client.patch(f"/api/workflows/{wf2['id']}", json={'status': 'published'})
    SENT.clear()
    client.post('/api/contacts/bulk', json={'action': 'add_to_workflow', 'workflow_id': wf2['id'], 'contact_ids': [ccid]})
    drain_workflows()
    code2 = _re.search(r'/r/([\w-]+)', SENT[-1][1]).group(1)
    assert pub.post(f'/r/{code2}', json={'rating': 2}).json.get('ask_feedback') is True
    pub.post(f'/r/{code2}', json={'rating': 2, 'feedback': 'Left a mess in the yard'})
    for _ in range(30):
        drain_workflows()
        cj = json.dumps(client.get(f'/api/contacts/{ccid}').json)
        if 'call-them-now' in cj: break
        time.sleep(0.1)
    assert 'unhappy customer' in cj and 'call-them-now' in cj and 'Left a mess in the yard' in cj
    rep_ = client.get('/api/reputation').json
    assert rep_['sent'] == 2 and rep_['rated'] == 2 and rep_['to_google'] == 1 and rep_['private'] == 1 and rep_['avg_rating'] == 3.5, rep_
    # --- missed-call text back ---
    c = A.db(); c.execute("UPDATE accounts SET twilio_sid='ACtest', twilio_token='tok', twilio_phone='+15550009999' WHERE id=?", (aid,)); c.commit(); c.close()
    client.patch('/api/settings', json={'missed_call_enabled': 1, 'missed_call_forward': ''})
    old_v = os.environ.get('TWILIO_VALIDATE')
    os.environ['TWILIO_VALIDATE'] = 'false'
    try:
        SENT.clear()
        x = pub.post('/webhooks/voice/twilio', data={'To': '+15550009999', 'From': '+15553017777', 'CallSid': 'CA1'})
        assert x.status_code == 200 and b'<Say>' in x.data and b'<Dial' not in x.data
        for _ in range(30):
            if SENT: break
            time.sleep(0.1)
        assert SENT and SENT[-1][0] == '+15553017777' and 'missed your call' in SENT[-1][1], SENT
        row = A.db().execute("SELECT * FROM calls WHERE call_sid='CA1'").fetchone()
        assert row['status'] == 'missed' and row['texted_back'] == 1
        client.patch('/api/settings', json={'missed_call_forward': '(555) 222-0000'})
        x = pub.post('/webhooks/voice/twilio', data={'To': '+15550009999', 'From': '+15556667777', 'CallSid': 'CA2'})
        assert b'<Dial' in x.data and b'+15552220000' in x.data
        SENT.clear()
        pub.post('/webhooks/voice/twilio/after', data={'To': '+15550009999', 'From': '+15556667777', 'CallSid': 'CA2', 'DialCallStatus': 'completed', 'DialCallDuration': '40'})
        time.sleep(0.3)
        assert SENT == [] and A.db().execute("SELECT status FROM calls WHERE call_sid='CA2'").fetchone()[0] == 'answered'
        pub.post('/webhooks/voice/twilio', data={'To': '+15550009999', 'From': '+15558889999', 'CallSid': 'CA3'})
        pub.post('/webhooks/voice/twilio/after', data={'To': '+15550009999', 'From': '+15558889999', 'CallSid': 'CA3', 'DialCallStatus': 'no-answer'})
        for _ in range(30):
            if SENT: break
            time.sleep(0.1)
        assert SENT and SENT[-1][0] == '+15558889999', SENT
        # same caller again within 30 min -> no duplicate text
        SENT.clear()
        pub.post('/webhooks/voice/twilio', data={'To': '+15550009999', 'From': '+15558889999', 'CallSid': 'CA4'})
        pub.post('/webhooks/voice/twilio/after', data={'To': '+15550009999', 'From': '+15558889999', 'CallSid': 'CA4', 'DialCallStatus': 'busy'})
        time.sleep(0.5)
        assert SENT == [], SENT
    finally:
        if old_v is None:
            os.environ.pop('TWILIO_VALIDATE', None)
        else:
            os.environ['TWILIO_VALIDATE'] = old_v
        client.patch('/api/settings', json={'missed_call_enabled': 0, 'missed_call_forward': ''})
        c = A.db(); c.execute("UPDATE accounts SET twilio_sid='', twilio_token='', twilio_phone='' WHERE id=?", (aid,)); c.commit(); c.close()
    s_html = pub.get('/signup').get_data(as_text=True)
    assert 'showRegister();' in s_html.split('function showRegister')[1] and pub.get('/login').status_code == 200
    print('V4 FEATURE TESTS PASSED')


def test_highlevel_import():
    """Import from HighLevel: preview, full import, paging, retry on 429, API-shape fallback, re-run safety, opt-outs, workflows, phone report."""
    TOKEN = 'pit-test-0000-1111-2222-333344445555'
    LOC = 'LocABC123def456'
    calls, state = [], {'rate_limited': False}

    class R:
        def __init__(self, status, body, headers=None):
            self.status_code, self._b, self.headers = status, body, headers or {}

        def json(self):
            return self._b

    CONTACTS = [
        {'id': 'c1', 'firstName': 'Dana', 'lastName': 'Oak', 'phone': '+19185550101', 'email': 'Dana@Example.com', 'tags': ['hot lead', 'tree removal'], 'source': 'facebook ad',
         'city': 'Tulsa', 'companyName': 'Oak LLC', 'dnd': False, 'dndSettings': {'SMS': {'status': 'active'}}, 'dateAdded': '2024-03-01T10:00:00.000Z',
         'customFields': [{'id': 'cf1', 'value': 'Oak'}, {'id': 'cf2', 'value': ['Front', 'Back']}, {'id': 'cf3', 'value': 'Removal'}], 'searchAfter': [1, 'c1']},
        {'id': 'c2', 'contactName': 'Eli Pine', 'email': 'eli@example.com', 'dnd': True, 'tags': [], 'searchAfter': [2, 'c2']},
        {'id': 'c3', 'firstName': 'No', 'lastName': 'Contact', 'searchAfter': [3, 'c3']},
        {'id': 'c4', 'firstName': 'Existing', 'lastName': 'Person', 'phone': '(918) 555-0199', 'city': 'Broken Arrow', 'tags': ['past customer'], 'searchAfter': [4, 'c4']},
    ]
    DEFN = {'name': 'New lead follow up', 'triggers': [{'type': 'contact_tag_added', 'name': 'Tag added'}],
            'actions': [{'id': 'a1', 'type': 'sms', 'name': 'Hello text', 'attributes': {'body': 'Hi {{contact.first_name}}, book here {{trigger_link.LINK1}}'}},
                        {'id': 'a2', 'type': 'wait', 'name': 'Wait', 'attributes': {'type': 'time', 'startAfter': {'value': 2, 'type': 'days'}}},
                        {'id': 'a3', 'type': 'add_contact_tag', 'name': 'Tag', 'attributes': {'tags': ['followed up']}},
                        {'id': 'a4', 'type': 'email', 'name': 'Email', 'attributes': {'subject': 'Hello', 'html': '<p>Hi <b>there</b></p><p>Bye</p>'}},
                        {'id': 'a5', 'type': 'voice_ai_call', 'name': 'AI call', 'attributes': {}}],
            'edges': [{'from': 'a1', 'to': 'a2'}, {'from': 'a2', 'to': 'a3'}, {'from': 'a3', 'to': 'a4'}, {'from': 'a4', 'to': 'a5'}]}

    def fake(method, url, headers=None, params=None, json=None, **kw):
        path = url.replace(A.GHL_BASE, '')
        params = params or {}
        calls.append((method, path, dict(params), json, headers.get('Version')))
        if headers.get('Authorization') != f'Bearer {TOKEN}':
            return R(401, {'message': 'Invalid JWT'})
        if path == f'/locations/{LOC}':
            return R(200, {'location': {'id': LOC, 'name': 'Waters Tree Service', 'email': 'office@waters.test', 'phone': '+19185550100', 'address': '1 Main St', 'city': 'Tulsa',
                                        'state': 'OK', 'postalCode': '74101', 'website': 'https://waters.test', 'timezone': 'America/Chicago'}})
        if path == f'/locations/{LOC}/customFields':
            return R(200, {'customFields': [{'id': 'cf1', 'name': 'Tree Type', 'dataType': 'TEXT', 'model': 'contact'},
                                            {'id': 'cf2', 'name': 'Yard Areas', 'dataType': 'MULTIPLE_OPTIONS', 'picklistOptions': ['Front', 'Back'], 'model': 'contact'},
                                            {'id': 'cf3', 'name': 'Job Kind', 'dataType': 'SINGLE_OPTIONS', 'picklistOptions': ['Removal', 'Trimming'], 'model': 'contact'}]})
        if path == f'/locations/{LOC}/tags':
            return R(200, {'tags': [{'id': 't1', 'name': 'hot lead'}, {'id': 't2', 'name': 'tree removal'}, {'id': 't3', 'name': 'unused tag'}]})
        if path == '/contacts/search':
            if json.get('pageLimit') == 1:
                return R(200, {'contacts': CONTACTS[:1], 'total': len(CONTACTS)})
            if json.get('searchAfter') and not state['rate_limited']:
                state['rate_limited'] = True
                return R(429, {'message': 'Too Many Requests'}, {'Retry-After': '1'})
            start = next((i + 1 for i, x in enumerate(CONTACTS) if x['searchAfter'] == json.get('searchAfter')), 0)
            return R(200, {'contacts': CONTACTS[start:start + json['pageLimit']], 'total': len(CONTACTS)})
        if path == '/opportunities/pipelines':
            return R(200, {'pipelines': [{'id': 'p1', 'name': 'Tree Jobs', 'stages': [{'id': 's2', 'name': 'Quoted', 'position': 1}, {'id': 's1', 'name': 'New', 'position': 0}]}]})
        if path == '/opportunities/search':
            if 'location_id' in params:  # this fake only speaks the v3 shape, to prove the fallback works
                return R(422, {'message': ['property location_id should not exist']})
            opps = [{'id': 'o1', 'name': 'Oak removal', 'monetaryValue': 1800, 'pipelineId': 'p1', 'pipelineStageId': 's2', 'status': 'open', 'contactId': 'c1', 'createdAt': '2024-03-02T10:00:00.000Z'},
                    {'id': 'o2', 'name': 'Pine trim', 'monetaryValue': 450, 'pipelineId': 'p1', 'pipelineStageId': 's1', 'status': 'won', 'contactId': 'c2'},
                    {'id': 'o3', 'name': 'Orphan', 'pipelineId': 'p1', 'pipelineStageId': 's1', 'status': 'open', 'contactId': 'zzz', 'contact': {}}]
            lim, pg = params.get('limit', 20), params.get('page', 1)
            return R(200, {'opportunities': opps[(pg - 1) * lim:pg * lim], 'meta': {'total': 3}})
        if path == '/calendars/':
            return R(200, {'calendars': [{'id': 'cal1', 'name': 'Free Estimate', 'description': '<p>On-site quote</p>', 'slotDuration': 45, 'slotDurationUnit': 'mins'}]})
        if path == '/links/':
            return R(200, {'links': [{'id': 'LINK1', 'name': 'Booking Page', 'redirectTo': 'https://waters.test/book', 'fieldKey': 'trigger_link.LINK1'},
                                     {'id': 'LINK2', 'name': 'Variable link', 'redirectTo': '{{custom_values.review}}'}]})
        if path == f'/locations/{LOC}/templates':
            return R(200, {'templates': [{'id': 'tp1', 'name': 'Quote follow up', 'type': 'sms', 'template': {'body': 'Hi {{contact.first_name}}, see {{ trigger_link.LINK1 }}'}}], 'totalCount': 1})
        if path == '/workflows/':
            return R(200, {'workflows': [{'id': 'w1', 'name': 'New lead follow up', 'status': 'published'}, {'id': 'w2', 'name': 'Review request', 'status': 'published'},
                                         {'id': 'w3', 'name': 'Old nurture', 'status': 'draft'}]})
        if path == '/workflows/w1/definition':
            return R(200, {'workflowId': 'w1', 'status': 'published', 'definition': DEFN, 'warnings': []})
        if path.startswith('/workflows/') and path.endswith('/definition'):
            return R(403, {'statusCode': 403, 'code': 'WORKFLOW_API_NOT_ENABLED_FOR_LOCATION', 'message': 'not enabled'})
        if path == f'/phone-system/numbers/location/{LOC}':
            return R(200, {'status': 'success', 'data': {'numbers': [{'phoneNumber': '+19185550100', 'friendlyName': 'Main line', 'capabilities': {'sms': True, 'voice': True}, 'isDefaultNumber': True}], 'isUnderLc': True}})
        if path == '/contacts/c1/notes':
            return R(200, {'notes': [{'id': 'n1', 'bodyText': 'Gate code 1234', 'dateAdded': '2024-03-03T10:00:00.000Z'}]})
        if path.startswith('/contacts/') and path.endswith('/notes'):
            return R(200, {'notes': []})
        if path == '/conversations/search':
            return R(200, {'conversations': [{'id': 'cv1', 'contactId': 'c1', 'sort': [5]}], 'total': 1})
        if path == '/conversations/cv1/messages':
            return R(200, {'messages': {'lastMessageId': 'm1', 'nextPage': False, 'messages': [
                {'id': 'm2', 'messageType': 'TYPE_SMS', 'direction': 'inbound', 'body': 'Yes please', 'dateAdded': '2024-03-01T11:05:00.000Z', 'status': 'delivered'},
                {'id': 'm1', 'messageType': 'TYPE_SMS', 'direction': 'outbound', 'body': 'Want a quote?', 'dateAdded': '2024-03-01T11:00:00.000Z', 'status': 'delivered'},
                {'id': 'm0', 'messageType': 'TYPE_CALL', 'direction': 'inbound', 'body': '', 'dateAdded': '2024-03-01T09:00:00.000Z'}]}})
        return R(404, {'message': f'Cannot {method} {path}'})

    old = (A._ghl_http, A._ghl_sleep, A.GHL_PAGE)
    A._ghl_http, A._ghl_sleep, A.GHL_PAGE = fake, (lambda s: None), 2
    try:
        cl = A.app.test_client()
        email = 'switcher@ghl.test'
        assert cl.post('/api/auth/register', json={'email': email, 'name': 'Switcher Co'}).status_code == 201
        assert cl.post('/api/auth/verify', json={'email': email, 'code': CODES[email]}).status_code == 200
        aid = cl.get('/api/me').json['id']
        assert A.app.test_client().post('/api/ghl/preview', json={'token': TOKEN, 'location_id': LOC}).status_code == 401
        # a contact that already exists here: must be matched by phone and updated, not duplicated
        existing_id = cl.post('/api/contacts', json={'first_name': 'Existing', 'phone': '9185550199', 'city': 'Tulsa'}).json['id']

        # bad input / bad token
        assert cl.post('/api/ghl/preview', json={'token': 'short', 'location_id': LOC}).status_code == 400
        assert cl.post('/api/ghl/preview', json={'token': TOKEN, 'location_id': 'bad id!'}).status_code == 400
        r = cl.post('/api/ghl/preview', json={'token': 'pit-wrong-0000-1111-2222-333344445555', 'location_id': LOC})
        assert r.status_code == 400 and 'refused' in r.json['error'], r.json

        # preview: counts only, nothing written
        r = cl.post('/api/ghl/preview', json={'token': 'Bearer ' + TOKEN, 'location_id': LOC})
        assert r.status_code == 200, r.json
        pv = r.json
        assert pv['location']['name'] == 'Waters Tree Service'
        sec = pv['sections']
        assert sec['contacts']['count'] == 4 and sec['tags']['count'] == 3 and sec['custom_fields']['count'] == 3, sec
        assert sec['pipelines']['count'] == 1 and sec['pipelines']['opportunities'] == 3, sec['pipelines']
        assert sec['workflows']['count'] == 3 and sec['workflows']['full_export'] is True and sec['links']['count'] == 2 and sec['templates']['count'] == 1
        assert pv['phone']['lc'] is True and pv['phone']['numbers'][0]['phone'] == '+19185550100'
        assert cl.get('/api/contacts').json['total'] == 1, 'preview must not import anything'

        def run(sections, **extra):
            r = cl.post('/api/ghl/import', json=dict({'token': TOKEN, 'location_id': LOC, 'sections': sections, 'location_name': 'Waters Tree Service'}, **extra))
            assert r.status_code == 201, r.json
            for _ in range(200):
                j = cl.get(f"/api/ghl/imports/{r.json['id']}").json['import']
                if j['status'] != 'running':
                    return j
                time.sleep(0.05)
            raise AssertionError('import did not finish')

        assert cl.post('/api/ghl/import', json={'token': TOKEN, 'location_id': LOC, 'sections': []}).status_code == 400
        job = run(A.GHL_SECTION_KEYS)
        assert job['status'] == 'completed', job
        pr = job['progress']
        assert all(pr[k]['status'] == 'done' for k in A.GHL_SECTION_KEYS), {k: (v['status'], v.get('error')) for k, v in pr.items()}
        assert state['rate_limited'], 'the 429 path was not exercised'
        assert (pr['contacts']['created'], pr['contacts']['updated'], pr['contacts']['skipped']) == (2, 1, 1), pr['contacts']

        c = A.db()
        rows = {r['external_id']: dict(r) for r in c.execute("SELECT * FROM contacts WHERE account_id=? AND external_id!=''", (aid,))}
        assert set(rows) == {'ghl:c1', 'ghl:c2', 'ghl:c4'}, set(rows)
        dana, eli, ex = rows['ghl:c1'], rows['ghl:c2'], rows['ghl:c4']
        assert dana['phone'] == '+19185550101' and dana['email'] == 'dana@example.com' and dana['company_name'] == 'Oak LLC' and dana['source'] == 'facebook ad'
        assert dana['created_at'].startswith('2024-03-01'), dana['created_at']
        assert dana['dnd'] == 1 and dana['email_dnd'] == 0, 'SMS opt-out must carry over'
        assert eli['dnd'] == 1 and eli['email_dnd'] == 1 and eli['first_name'] == 'Eli' and eli['last_name'] == 'Pine'
        assert ex['id'] == existing_id and ex['city'] == 'Broken Arrow' and ex['last_name'] == 'Person' and ex['first_name'] == 'Existing', 'existing contact is matched by phone and updated, not duplicated'
        assert sorted(json.loads(dana['custom_fields']).items()) == [('job_kind', 'Removal'), ('tree_type', 'Oak'), ('yard_areas', 'Front, Back')], dana['custom_fields']
        defs = {r['field_key']: r for r in c.execute('SELECT * FROM custom_field_defs WHERE account_id=?', (aid,))}
        assert defs['job_kind']['field_type'] == 'dropdown' and json.loads(defs['job_kind']['options']) == ['Removal', 'Trimming']
        tags = {r['name'] for r in c.execute('SELECT name FROM tags WHERE account_id=?', (aid,))}
        assert {'hot lead', 'tree removal', 'unused tag', 'past customer'} <= tags, tags
        assert dana['tags'] == 'hot lead, tree removal' and ex['tags'] == 'past customer'
        # nothing may be sent or enrolled by an import
        assert c.execute('SELECT COUNT(*) FROM workflow_enrollments e JOIN workflows w ON w.id=e.workflow_id WHERE w.account_id=?', (aid,)).fetchone()[0] == 0

        pipe = c.execute("SELECT * FROM pipelines WHERE account_id=? AND name='Tree Jobs'", (aid,)).fetchone()
        stages = [r['name'] for r in c.execute('SELECT name FROM pipeline_stages WHERE pipeline_id=? ORDER BY position', (pipe['id'],))]
        assert stages == ['New', 'Quoted'], stages
        opps = {r['external_id']: dict(r) for r in c.execute("SELECT o.*, s.name AS stage FROM opportunities o JOIN pipeline_stages s ON s.id=o.stage_id WHERE o.account_id=?", (aid,))}
        assert set(opps) == {'ghl:o1', 'ghl:o2'}, set(opps)
        assert opps['ghl:o1']['stage'] == 'Quoted' and opps['ghl:o1']['value'] == 1800 and opps['ghl:o1']['contact_id'] == dana['id'] and opps['ghl:o1']['created_at'].startswith('2024-03-02')
        assert opps['ghl:o2']['status'] == 'won' and opps['ghl:o2']['contact_id'] == eli['id']
        assert (pr['pipelines']['created'], pr['pipelines']['skipped']) == (2, 1) and any('opportunit' in w for w in job['report']['warnings'])
        assert any(x[1] == '/opportunities/search' and 'locationId' in x[2] and x[4] == 'v3' for x in calls), 'v3 fallback not used'

        cal = c.execute("SELECT * FROM calendars WHERE account_id=? AND name='Free Estimate'", (aid,)).fetchone()
        assert cal['duration'] == 45 and cal['description'] == 'On-site quote'
        link = c.execute('SELECT * FROM trigger_links WHERE account_id=?', (aid,)).fetchall()
        assert len(link) == 1 and link[0]['slug'] == 'booking_page' and link[0]['url'] == 'https://waters.test/book'
        assert any('Variable link' in w for w in job['report']['warnings'])
        tpl = c.execute('SELECT * FROM templates WHERE account_id=?', (aid,)).fetchone()
        assert tpl['body'] == 'Hi {{contact.first_name}}, see {{trigger_link.booking_page}}', tpl['body']

        wfs = {r['name']: dict(r) for r in c.execute('SELECT * FROM workflows WHERE account_id=?', (aid,))}
        assert set(wfs) == {'New lead follow up', 'Review request', 'Old nurture'} and all(w['status'] == 'draft' for w in wfs.values()), 'imported workflows must never be live'
        w1 = wfs['New lead follow up']
        steps = json.loads(w1['steps'])
        assert w1['trigger_type'] == 'tag_added' and [s['action'] for s in steps] == ['send_sms', 'wait', 'add_tag', 'send_email'], steps
        assert steps[0]['config']['message'] == 'Hi {{contact.first_name}}, book here {{trigger_link.booking_page}}'
        assert steps[1]['config']['minutes'] == 2880 and steps[2]['config']['tag'] == 'followed up' and steps[3]['config']['body'] == 'Hi there\nBye', steps
        assert json.loads(wfs['Review request']['steps']) == [] and wfs['Review request']['trigger_type'] == 'manual'
        rep_wf = {w['name']: w for w in job['report']['workflows']}
        assert rep_wf['New lead follow up']['result'] == 'converted' and any('AI call' in n for n in rep_wf['New lead follow up']['notes'])
        assert rep_wf['Review request']['result'] == 'rebuild' and rep_wf['Old nurture']['result'] == 'rebuild'
        assert sum(1 for x in calls if x[1].endswith('/definition')) == 3, 'stop asking for definitions once HighLevel says export is off (1 preview + 2 import)'

        assert c.execute('SELECT body, created_at FROM notes WHERE contact_id=?', (dana['id'],)).fetchone()['body'] == 'Gate code 1234'
        conv = c.execute('SELECT * FROM conversations WHERE contact_id=?', (dana['id'],)).fetchone()
        msgs = c.execute('SELECT direction, body, status, channel FROM messages WHERE conversation_id=? ORDER BY sent_at', (conv['id'],)).fetchall()
        assert [(m['direction'], m['body'], m['status']) for m in msgs] == [('outbound', 'Want a quote?', 'delivered'), ('inbound', 'Yes please', 'received')], [dict(m) for m in msgs]
        assert conv['last_message'] == 'Yes please' and conv['last_direction'] == 'inbound' and conv['unread'] == 0
        acct = c.execute('SELECT * FROM accounts WHERE id=?', (aid,)).fetchone()
        assert acct['business_email'] == 'office@waters.test' and acct['business_phone'] == '+19185550100' and 'Tulsa' in acct['business_address'] and acct['name'] == 'Switcher Co'
        assert job['report']['phone']['lc'] is True and job['location_name'] == 'Waters Tree Service'
        # the token must never be stored
        dump = '\n'.join(c.iterdump())
        assert TOKEN not in dump and 'pit-test' not in dump, 'token leaked into the database'
        c.close()
        assert any(str(b.get('title', '')).startswith('Import from HighLevel') for b in cl.get('/api/bulk-actions').json['actions']), cl.get('/api/bulk-actions').json['actions']

        # second run: nothing is duplicated
        before = {t: A.db().execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0] for t in ('contacts', 'opportunities', 'tags', 'custom_field_defs', 'pipelines', 'pipeline_stages', 'calendars', 'trigger_links', 'templates', 'workflows', 'notes', 'messages', 'contact_tags')}
        job2 = run(A.GHL_SECTION_KEYS)
        after = {t: A.db().execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0] for t in before}
        assert job2['status'] == 'completed' and before == after, (before, after)
        assert job2['progress']['contacts']['created'] == 0 and all(w['result'] == 'exists' for w in job2['report']['workflows'])
        # "skip" mode leaves existing contacts untouched
        c = A.db(); c.execute("UPDATE contacts SET company_name='' WHERE external_id='ghl:c1'"); c.commit(); c.close()
        job3 = run(['contacts'], duplicate_mode='skip')
        assert job3['progress']['contacts']['skipped'] == 4 and A.db().execute("SELECT company_name FROM contacts WHERE external_id='ghl:c1'").fetchone()[0] == ''
        # a section the token cannot read fails on its own without stopping the rest
        orig = fake

        def no_tags(method, url, **kw):
            return R(401, {'message': 'The token is not authorized for this scope.'}) if url.endswith('/tags') else orig(method, url, **kw)
        A._ghl_http = no_tags
        job4 = run(['tags', 'links'])
        assert job4['status'] == 'completed' and job4['progress']['tags']['status'] == 'error' and job4['progress']['links']['status'] == 'done', job4['progress']
        pv = cl.post('/api/ghl/preview', json={'token': TOKEN, 'location_id': LOC}).json
        assert pv['sections']['tags']['ok'] is False and pv['sections']['contacts']['ok'] is True
        assert len(cl.get('/api/ghl/imports').json['imports']) == 4
        # another account cannot read this account's import
        other = A.app.test_client()
        login(other, 'owner@example.com')
        assert other.get(f"/api/ghl/imports/{job['id']}").status_code == 404
    finally:
        A._ghl_http, A._ghl_sleep, A.GHL_PAGE = old
    # converter details
    assert A._ghl_wait_minutes({'startAfter': {'value': '3', 'type': 'hours'}}) == 180 and A._ghl_wait_minutes({'x': 1}) is None
    tt, steps, notes = A.ghl_convert_workflow({'triggers': [], 'actions': [{'id': 'x', 'type': 'if_else', 'name': 'Split'}, {'id': 'y', 'type': 'sms', 'attributes': {'body': 'A'}}, {'id': 'z', 'type': 'sms', 'attributes': {'body': 'B'}}],
                                              'edges': [{'from': 'x', 'to': 'y', 'branch': 'b1'}, {'from': 'x', 'to': 'z', 'branch': 'no'}]})
    assert tt == 'manual' and steps == [] and any('branches' in n for n in notes), (steps, notes)
    print('HIGHLEVEL IMPORT TESTS PASSED')


if __name__ == '__main__':
    try:
        test_everything()
        test_v2_features()
        test_google_and_bulk()
        test_sendivo()
        test_email_connect()
        test_growth_features()
        test_v4_features()
        test_highlevel_import()
        test_legacy_db_migration()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
