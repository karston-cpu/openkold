"""End-to-end API tests. Run: python -m pytest tests/ -q   (or: python tests/test_app.py)

Uses a throwaway SQLite DB and a fake SMS provider; no network access."""
import os
import sys
import io
import json
import tempfile
import sqlite3
import shutil

TMP = tempfile.mkdtemp(prefix='koldemail-test-')
os.environ['DATABASE_URL'] = 'sqlite:///' + os.path.join(TMP, 'test.db').replace('\\', '/')
os.environ['KOLDEMAIL_NO_WORKERS'] = '1'
os.environ['SMTP_HOST'] = ''
os.environ['SECRET_KEY'] = 'test'
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'app'))

import app as A  # noqa: E402

SENT = []


class FakeSMS:
    def send(self, to, body):
        SENT.append((to, body))
        return True, ''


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


if __name__ == '__main__':
    try:
        test_everything()
        test_legacy_db_migration()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
