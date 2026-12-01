/* KoldEmail CRM dashboard — vanilla JS, no build step. All user data goes through esc(). */
'use strict';

// ---------- core helpers ----------
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ESC[c]);
const S = { me: null, fields: [], cfDefs: [], operators: {}, cfTypes: [], tags: [], merge: [], smartLists: [], accounts: null, timers: [], pipelines: [], calendars: [] };

async function api(path, opts = {}) {
  const o = { credentials: 'same-origin', headers: {}, ...opts };
  if (o.body !== undefined && !(o.body instanceof FormData) && typeof o.body !== 'string') o.body = JSON.stringify(o.body);
  if (typeof o.body === 'string') o.headers['Content-Type'] = 'application/json';
  const r = await fetch('/api' + path, o);
  if (r.status === 401) { location.href = '/login'; throw new Error('Signed out'); }
  let d = {};
  try { d = await r.json(); } catch (e) { /* non-JSON */ }
  if (!r.ok) { const e = new Error(d.error || `Request failed (${r.status})`); e.data = d; e.status = r.status; throw e; }
  return d;
}
const post = (p, b) => api(p, { method: 'POST', body: b ?? {} });
const patch = (p, b) => api(p, { method: 'PATCH', body: b ?? {} });
const del = (p) => api(p, { method: 'DELETE' });

function toast(msg, type = 'ok') {
  const el = document.createElement('div');
  el.className = 'toast' + (type === 'err' ? ' err' : '');
  el.textContent = msg;
  $('#toast-root').appendChild(el);
  setTimeout(() => el.remove(), type === 'err' ? 6000 : 3500);
}
async function act(fn, okMsg) {
  try { const r = await fn(); if (okMsg) toast(okMsg); return r; } catch (e) { if (e.message !== 'Signed out') toast(e.message, 'err'); return undefined; }
}
function fmtDate(s, withTime = true) {
  if (!s) return '';
  const d = new Date(String(s).length === 10 ? s + 'T00:00:00' : s);
  if (isNaN(d)) return esc(s);
  return withTime ? d.toLocaleString([], { month: 'short', day: 'numeric', year: 'numeric', hour: 'numeric', minute: '2-digit' }) : d.toLocaleDateString([], { month: 'short', day: 'numeric', year: 'numeric' });
}
function fmtPhone(p) {
  const m = /^\+1(\d{3})(\d{3})(\d{4})$/.exec(p || '');
  return m ? `(${m[1]}) ${m[2]}-${m[3]}` : (p || '');
}
function money(v) { return '$' + Number(v || 0).toLocaleString(undefined, { maximumFractionDigits: 0 }); }
function displayName(c) { return (c.name || `${c.first_name || ''} ${c.last_name || ''}`.trim()) || fmtPhone(c.phone) || c.email || '(no name)'; }
function tagHtml(t) { const col = /^#[0-9a-f]{6}$/i.test(t.color || '') ? t.color : '#8c72f5'; return `<span class="tag" style="background:${col}26;color:${col}">${esc(t.name)}</span>`; }
function pill(status) { const s = String(status || '').split(':')[0]; return `<span class="pill st-${esc(s)}">${esc(status)}</span>`; }
function ic(name, cls = '') { return `<svg class="i ${cls}"><use href="#i-${name}"/></svg>`; }
function initials(s) { const p = String(s || '?').replace(/@.*/, '').split(/[\s._-]+/).filter(Boolean); return ((p[0] || '?')[0] + (p[1] ? p[1][0] : '')).toUpperCase(); }

// ---------- theme ----------
const THEME_MODES = [['graphite', 'Graphite', ['#0f1115', '#171a20', '#262a33']], ['midnight', 'Midnight', ['#0b1020', '#121a30', '#1f2a45']], ['light', 'Light', ['#f4f5f8', '#ffffff', '#e3e6ec']]];
const ACCENTS = [['Blue', '#3b82f6'], ['Indigo', '#6366f1'], ['Violet', '#8b5cf6'], ['Pink', '#ec4899'], ['Rose', '#f43f5e'], ['Red', '#dc2626'], ['Orange', '#f97316'], ['Amber', '#f59e0b'], ['Lime', '#65a30d'], ['Emerald', '#10b981'], ['Teal', '#14b8a6'], ['Cyan', '#06b6d4'], ['Sky', '#0ea5e9'], ['Slate', '#64748b'], ['Stone', '#78716c'], ['Gold', '#ca8a04'], ['Forest', '#15803d'], ['Navy', '#1e40af']];
function getTheme() { try { return Object.assign({ mode: 'graphite', accent: '#3b82f6' }, JSON.parse(localStorage.getItem('ok-theme') || '{}')); } catch (e) { return { mode: 'graphite', accent: '#3b82f6' }; } }
function applyTheme(t) {
  if (!/^#[0-9a-f]{6}$/i.test(t.accent || '')) t.accent = '#3b82f6';
  if (!THEME_MODES.find((m) => m[0] === t.mode)) t.mode = 'graphite';
  localStorage.setItem('ok-theme', JSON.stringify(t));
  document.documentElement.dataset.theme = t.mode;
  document.documentElement.style.setProperty('--accent', t.accent);
  const n = parseInt(t.accent.slice(1), 16), lum = (0.299 * (n >> 16) + 0.587 * ((n >> 8) & 255) + 0.114 * (n & 255)) / 255;
  document.documentElement.style.setProperty('--on-accent', lum > 0.68 ? '#111' : '#fff');
}
function themePickerHtml(t) {
  return `<div class="section-title" style="margin-top:0">Theme</div><div class="theme-modes">${THEME_MODES.map(([k, l, c]) => `<button class="theme-mode ${t.mode === k ? 'on' : ''}" onclick="setThemeMode('${k}')"><div class="theme-swatch">${c.map((x) => `<span style="background:${x}"></span>`).join('')}<span style="background:${esc(t.accent)}"></span></div>${l}</button>`).join('')}</div>
  <div class="section-title">Accent color</div><div class="swatches">${ACCENTS.map(([l, c]) => `<button class="swatch ${t.accent.toLowerCase() === c ? 'on' : ''}" title="${l}" style="background:${c}" onclick="setAccent('${c}')"></button>`).join('')}</div>
  <div class="row" style="margin-top:12px"><label class="check" style="font-size:13px">Custom <input type="color" value="${esc(t.accent)}" oninput="setAccent(this.value,true)"></label><span class="grow"></span><button class="btn-sec btn-sm" onclick="applyTheme({mode:'graphite',accent:'#3b82f6'});refreshThemeUi()">Reset</button></div>`;
}
function refreshThemeUi() { const t = getTheme(); const p = $('.theme-pop'); if (p) p.innerHTML = themePickerHtml(t); const s = $('#appearance-body'); if (s) s.innerHTML = themePickerHtml(t); }
function setThemeMode(m) { const t = getTheme(); t.mode = m; applyTheme(t); refreshThemeUi(); }
function setAccent(c, live) { const t = getTheme(); t.accent = c; applyTheme(t); if (!live) refreshThemeUi(); }
function openThemePicker(btn) { const el = openPopover(btn, `<div class="theme-pop">${themePickerHtml(getTheme())}</div>`); el.style.width = '300px'; }
applyTheme(getTheme());

function debounce(fn, ms = 300) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }
function clearTimers() { S.timers.forEach(clearInterval); S.timers = []; }

// ---------- modal / popover ----------
function openModal(html, cls = '') {
  const bg = document.createElement('div');
  bg.className = 'modal-bg';
  bg.innerHTML = `<div class="modal ${cls}">${html}</div>`;
  bg.addEventListener('mousedown', (e) => { if (e.target === bg) closeModal(bg); });
  $('#modal-root').appendChild(bg);
  const first = $('input:not([type=checkbox]):not([type=hidden]),textarea,select', bg);
  if (first) setTimeout(() => first.focus(), 30);
  return bg;
}
function closeModal(el) {
  const m = el ? (el.closest ? el.closest('.modal-bg') : el) : $$('.modal-bg').pop();
  if (m) m.remove();
  closePopover();
}
function modalHead(title) { return `<div class="modal-head"><h3>${title}</h3><button class="icon-btn" onclick="closeModal(this)">${ic('x')}</button></div>`; }
function closePopover() { $('#popover-root').innerHTML = ''; }
document.addEventListener('mousedown', (e) => {
  if (!e.target.closest('.popover') && !e.target.closest('[data-pop]')) closePopover();
  if (!e.target.closest('.account-switcher')) $('#account-menu')?.classList.remove('show');
});
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') { if ($('.popover')) closePopover(); else closeModal(); } });
function openPopover(anchor, html) {
  closePopover();
  const r = anchor.getBoundingClientRect();
  const el = document.createElement('div');
  el.className = 'popover';
  el.innerHTML = html;
  $('#popover-root').appendChild(el);
  const left = Math.min(window.scrollX + r.left, window.scrollX + window.innerWidth - 320);
  let top = window.scrollY + r.bottom + 4;
  if (r.bottom + 390 > window.innerHeight && r.top > 390) top = window.scrollY + r.top - el.offsetHeight - 4;
  el.style.left = Math.max(8, left) + 'px';
  el.style.top = top + 'px';
  return el;
}

// ---------- merge-field (variable) picker + composer ----------
function insertAtCursor(target, text) {
  const el = typeof target === 'string' ? document.getElementById(target) : target;
  if (!el) return;
  const s = el.selectionStart ?? el.value.length, e = el.selectionEnd ?? el.value.length;
  el.value = el.value.slice(0, s) + text + el.value.slice(e);
  el.focus();
  el.selectionStart = el.selectionEnd = s + text.length;
  el.dispatchEvent(new Event('input', { bubbles: true }));
}
function openVarPicker(btn, targetId) {
  const render = (q) => S.merge.map((g) => {
    const items = g.fields.filter((f) => !q || (f.label + f.token).toLowerCase().includes(q));
    if (!items.length) return '';
    return `<div class="pop-group">${esc(g.label)}</div>` + items.map((f) => `<div class="pop-item" data-token="${esc(f.token)}"><span>${esc(f.label)}</span><code>${esc(f.token)}</code></div>`).join('');
  }).join('') || '<div class="empty">No matches</div>';
  const pop = openPopover(btn, `<input placeholder="Search variables…" id="var-search"><div id="var-list">${render('')}</div>`);
  const list = $('#var-list', pop);
  $('#var-search', pop).addEventListener('input', (e) => { list.innerHTML = render(e.target.value.toLowerCase().trim()); });
  list.addEventListener('click', (e) => {
    const it = e.target.closest('.pop-item');
    if (it) { insertAtCursor(targetId, it.dataset.token); closePopover(); }
  });
  setTimeout(() => $('#var-search', pop).focus(), 20);
}
async function openTemplatePicker(btn, targetId) {
  const d = await act(() => api('/templates'));
  if (!d) return;
  const pop = openPopover(btn, (d.templates.length ? d.templates.map((t) => `<div class="pop-item" data-id="${t.id}"><span>${esc(t.name)}</span></div>`).join('') : '<div class="empty">No templates yet.<br><a href="#/templates">Create one</a></div>'));
  pop.addEventListener('click', (e) => {
    const it = e.target.closest('.pop-item');
    if (!it) return;
    const t = d.templates.find((x) => String(x.id) === it.dataset.id);
    const el = document.getElementById(targetId);
    if (el && t) { el.value = t.body; el.dispatchEvent(new Event('input', { bubbles: true })); }
    closePopover();
  });
}
function smsCount(text) {
  const uni = /[^\x00-\x7F]/.test(text);
  const len = text.length;
  const seg = uni ? (len <= 70 ? 1 : Math.ceil(len / 67)) : (len <= 160 ? 1 : Math.ceil(len / 153));
  return `${len} chars · ${len ? seg : 0} SMS segment${seg === 1 ? '' : 's'}${uni ? ' (unicode)' : ''}`;
}
/* composer(id, value, opts) — textarea + Variables / Templates / Preview toolbar */
function composer(id, value = '', opts = {}) {
  return `<div class="composer"><textarea id="${id}" rows="${opts.rows || 4}" placeholder="${esc(opts.placeholder || 'Hi {{contact.first_name|there}}, …')}" ${opts.oninput ? `oninput="${opts.oninput}"` : ''} data-composer>${esc(value)}</textarea>
  <div class="composer-bar"><button type="button" class="btn-sec btn-sm" data-pop onclick="openVarPicker(this,'${id}')">{ } Variables</button>
  ${opts.noTemplates ? '' : `<button type="button" class="btn-sec btn-sm" data-pop onclick="openTemplatePicker(this,'${id}')">❐ Templates</button>`}
  ${opts.noPreview ? '' : `<button type="button" class="btn-sec btn-sm" onclick="previewMerge('${id}'${opts.contactId ? ',' + Number(opts.contactId) : ''})">👁 Preview</button>`}
  ${opts.sms === false ? '' : `<span class="counter" id="${id}-count">${smsCount(value)}</span>`}</div><div id="${id}-preview"></div></div>`;
}
document.addEventListener('input', (e) => {
  if (e.target.matches && e.target.matches('textarea[data-composer]')) {
    const c = document.getElementById(e.target.id + '-count');
    if (c) c.textContent = smsCount(e.target.value);
  }
});
async function previewMerge(id, contactId) {
  const el = document.getElementById(id);
  const box = document.getElementById(id + '-preview');
  const d = await act(() => post('/merge-fields/preview', { text: el.value, contact_id: contactId || null }));
  if (d && box) box.innerHTML = `<div class="preview-box"><div class="muted small" style="margin-bottom:4px">Preview${d.contact_name ? ' for ' + esc(d.contact_name) : ' (no contacts yet — sample data blank)'} · ${d.chars} chars · ${d.segments} segment(s)</div>${esc(d.rendered) || '<span class="muted">(empty)</span>'}</div>`;
}

// ---------- bootstrap ----------
async function loadMeta() {
  const [me, f, t, m, sl, pl, cl] = await Promise.all([api('/me'), api('/fields'), api('/tags'), api('/merge-fields'), api('/smart-lists'), api('/pipelines'), api('/calendars')]);
  S.pipelines = pl.pipelines; S.calendars = cl.calendars;
  S.me = me; S.fields = f.fields; S.cfDefs = f.custom_fields; S.operators = f.operators; S.cfTypes = f.cf_types;
  S.tags = t.tags; S.merge = m.groups; S.smartLists = sl.smart_lists;
  $('#user-email').textContent = me.user ? me.user.email : 'API key session';
  $('#user-avatar').textContent = initials(me.user ? (me.user.name || me.user.email) : 'API');
}
async function refreshTags() { S.tags = (await api('/tags')).tags; }
async function refreshFields() {
  const [f, m] = await Promise.all([api('/fields'), api('/merge-fields')]);
  S.fields = f.fields; S.cfDefs = f.custom_fields; S.merge = m.groups;
}
async function loadAccounts() {
  const d = await api('/accounts');
  S.accounts = d;
  $('#current-account-name').textContent = d.current.name;
  $('#acct-avatar').textContent = initials(d.current.name);
  const all = [d.home, ...d.sub_accounts].filter(Boolean);
  let html = all.map((a) => `<a href="#" class="${a.id === d.current.id ? 'cur' : ''}" onclick="switchAccount(${a.id});return false">${a.id === d.current.id ? '✓ ' : ''}${esc(a.name)}${a.id === d.home?.id && d.sub_accounts.length ? ' <span class="muted small">(agency)</span>' : ''}</a>`).join('');
  if (d.home && !d.home.parent_account_id) html += `<a href="#" onclick="newSubAccount();return false" style="color:var(--accent)">+ New sub-account</a>`;
  $('#account-menu').innerHTML = html;
}
function toggleAccountMenu(e) { e.stopPropagation(); $('#account-menu').classList.toggle('show'); }
async function switchAccount(id) {
  if (S.accounts && id === S.accounts.current.id) { $('#account-menu').classList.remove('show'); return; }
  if (await act(() => post(`/accounts/${id}/switch`))) { location.hash = '#/dashboard'; location.reload(); }
}
function newSubAccount() {
  $('#account-menu').classList.remove('show');
  openModal(`${modalHead('New sub-account')}
  <div class="fg"><label>Business / client name</label><input id="sa-name" placeholder="Waters Tree Service"></div>
  <div class="hint" style="margin-bottom:12px">Each sub-account has its own contacts, phone number, campaigns and workflows. You can add its Twilio details later in Settings after switching to it.</div>
  <div class="grid2"><div class="fg"><label>Twilio Account SID (optional)</label><input id="sa-sid" placeholder="AC…"></div><div class="fg"><label>Twilio Auth Token (optional)</label><input id="sa-token" type="password"></div></div>
  <div class="fg"><label>Twilio phone number (optional)</label><input id="sa-phone" placeholder="+15551234567"></div>
  <div class="modal-foot"><button class="btn-sec" onclick="closeModal(this)">Cancel</button><button onclick="createSubAccount(this)">Create</button></div>`);
}
async function createSubAccount(btn) {
  const body = { name: $('#sa-name').value.trim(), twilio_sid: $('#sa-sid').value.trim(), twilio_token: $('#sa-token').value.trim(), twilio_phone: $('#sa-phone').value.trim() };
  if (await act(() => post('/accounts', body), 'Sub-account created')) { closeModal(btn); loadAccounts(); if (location.hash.startsWith('#/settings')) route(); }
}
async function refreshUnread() {
  try {
    const st = await api('/stats');
    const b = $('#unread-badge');
    b.hidden = !st.unread; b.textContent = st.unread;
  } catch (e) { /* ignore */ }
}

// ---------- router ----------
const PAGES = { dashboard: pageDashboard, conversations: pageConversations, contacts: pageContacts, opportunities: pageOpportunities, calendars: pageCalendars, campaigns: pageCampaigns, workflows: pageWorkflows, templates: pageTemplates, links: pageLinks, sites: pageSites, reputation: pageReputation, forms: pageForms, settings: pageSettings };
const TITLES = { dashboard: 'Dashboard', conversations: 'Conversations', contacts: 'Contacts', opportunities: 'Opportunities', calendars: 'Calendars', campaigns: 'Campaigns', workflows: 'Workflows', templates: 'Templates', links: 'Trigger Links', sites: 'Sites & Funnels', reputation: 'Reputation', forms: 'Forms', settings: 'Settings' };
async function route() {
  clearTimers();
  closePopover();
  const parts = (location.hash.replace(/^#\/?/, '') || 'dashboard').split('/');
  const page = PAGES[parts[0]] ? parts[0] : 'dashboard';
  $$('#nav a').forEach((a) => a.classList.toggle('active', a.dataset.page === page));
  $('#page-title').textContent = TITLES[page];
  $('#topbar-right').innerHTML = '';
  $('#page').innerHTML = '<div class="empty">Loading…</div>';
  try { await PAGES[page](parts.slice(1)); } catch (e) { if (e.message !== 'Signed out') $('#page').innerHTML = `<div class="card empty">Couldn't load this page: ${esc(e.message)}</div>`; }
}
window.addEventListener('hashchange', route);

// =====================================================================
// DASHBOARD
// =====================================================================
async function pageDashboard() {
  const st = await api('/stats');
  const set = await api('/settings');
  const ico = { review: '⭐', call: '📞', webchat: '💬', link_click: '🔗', email_in: '✉', note: '📝', task: '✓', dnd: '🚫', sms_out: '➚', sms_in: '✉', sms_failed: '⚠', tag: '🏷', created: '＋', form: '☰', email_out: '@' };
  $('#page').innerHTML = `
  ${!set.sms_provider ? `<div class="card" style="border-color:#f5b84a66"><b>Connect a phone number to start texting.</b> <span class="muted">Add your Twilio details in</span> <a href="#/settings/phone">Settings → Phone & SMS</a>.</div>` : ''}
  <div class="stats">
    <div class="stat"><div class="stat-num">${st.contacts.toLocaleString()}</div><div class="stat-label">Contacts <span class="muted">(+${st.contacts_7d} this week)</span></div></div>
    <div class="stat"><div class="stat-num">${st.unread}</div><div class="stat-label">Unread conversations</div></div>
    <div class="stat"><div class="stat-num">${st.sent_7d.toLocaleString()}</div><div class="stat-label">SMS sent (7 days)</div></div>
    <div class="stat"><div class="stat-num">${st.received_7d.toLocaleString()}</div><div class="stat-label">Replies received (7 days)</div></div>
    <div class="stat"><div class="stat-num">${st.campaigns_active}</div><div class="stat-label">Active campaigns</div></div>
    <div class="stat"><div class="stat-num">${st.workflows_live}</div><div class="stat-label">Live workflows</div></div>
    <div class="stat"><div class="stat-num">${money(st.pipeline_open_value)}</div><div class="stat-label">Open pipeline (${st.pipeline_open_count} deals)</div></div>
    <div class="stat"><div class="stat-num">${money(st.won_30d)}</div><div class="stat-label">Won (30 days)</div></div>
    <div class="stat"><div class="stat-num">${st.appointments_upcoming}</div><div class="stat-label">Upcoming appointments</div></div>
  </div>
  <div class="small muted" style="margin:4px 2px 8px;font-weight:600;letter-spacing:.02em">LAST 30 DAYS</div>
  <div class="stats">
    <div class="stat"><div class="stat-num">${st.sms_30d.toLocaleString()}</div><div class="stat-label">Texts sent</div></div>
    <div class="stat"><div class="stat-num">${st.email_30d.toLocaleString()}</div><div class="stat-label">Emails sent</div></div>
    <div class="stat"><div class="stat-num">${st.replied_contacts_30d.toLocaleString()}</div><div class="stat-label">Contacts who replied</div></div>
    <div class="stat"><div class="stat-num" style="color:var(--ok)">${st.reply_rate_30d}%</div><div class="stat-label">Reply rate</div></div>
    <div class="stat"><div class="stat-num">${st.clicks_30d.toLocaleString()}</div><div class="stat-label">Link clicks</div></div>
  </div>
  ${st.upcoming.length ? `<div class="card"><h3>Upcoming appointments</h3>${st.upcoming.map((a) => `<div class="timeline-item"><div class="tl-ico">${ic('calendar')}</div><div class="grow"><b>${fmtDate(a.start_at)}</b> · <a href="#/contacts/${a.contact_id}">${esc(a.contact_name || fmtPhone(a.contact_phone))}</a><div class="muted small">${esc(a.calendar_name)}</div></div></div>`).join('')}</div>` : ''}
  <div class="grid2">
    <div class="card"><h3>Recent activity</h3>${st.recent.length ? st.recent.map((a) => `<div class="timeline-item"><div class="tl-ico">${ico[a.type] || '•'}</div><div class="grow"><div><a href="#/contacts/${a.contact_id}">${esc(a.contact_name || fmtPhone(a.contact_phone) || 'Contact')}</a> <span class="muted small">${esc(a.type.replace('_', ' '))}</span></div><div class="small" style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(a.detail)}</div><div class="muted small">${fmtDate(a.created_at)}</div></div></div>`).join('') : '<div class="empty">No activity yet</div>'}</div>
    <div class="card"><h3>Open tasks (${st.tasks_open})</h3>${st.tasks.length ? st.tasks.map((t) => `<div class="timeline-item"><input type="checkbox" onchange="completeTask(${t.id},this)"><div class="grow"><div>${esc(t.title)}</div><div class="muted small"><a href="#/contacts/${t.contact_id}">${esc(t.contact_name || fmtPhone(t.contact_phone) || 'Contact')}</a>${t.due_at ? ' · due ' + fmtDate(t.due_at) : ''}</div></div></div>`).join('') : '<div class="empty">No open tasks</div>'}</div>
  </div>`;
}
async function completeTask(id, cb) { if (await act(() => post(`/tasks/${id}/done`, { done: cb.checked ? 1 : 0 }), cb.checked ? 'Task completed' : 'Task reopened')) { /* keep */ } }

// =====================================================================
// CONTACTS (GHL-style smart lists, filters, columns, bulk actions)
// =====================================================================
const DEFAULT_COLS = ['phone', 'email', 'tags', 'created_at'];
const CS = { q: '', conditions: [], match: 'all', page: 1, per_page: 50, sort: 'created_at', dir: 'desc', listId: '', selected: new Set(), selectAll: false, total: 0, rows: [], showFilters: false, draft: [] };
function colsKey() { return 'ke_cols_' + (S.me?.id || 0); }
function getCols() { try { const c = JSON.parse(localStorage.getItem(colsKey())); if (Array.isArray(c) && c.length) return c; } catch (e) { /* default */ } return DEFAULT_COLS.slice(); }
function fieldDef(key) { return S.fields.find((f) => f.key === key); }
function fieldLabel(key) { return key === 'name' ? 'Name' : (fieldDef(key)?.label || key); }

const OPS_BY_TYPE = {
  text: ['is', 'is_not', 'contains', 'not_contains', 'starts_with', 'ends_with', 'is_empty', 'is_not_empty'],
  number: ['is', 'is_not', 'gt', 'lt', 'is_empty', 'is_not_empty'],
  date: ['before', 'after', 'in_last_days', 'more_than_days_ago', 'is_empty', 'is_not_empty'],
  tags: ['has_tag', 'not_has_tag', 'is_empty', 'is_not_empty'],
  bool: ['is'],
  dropdown: ['is', 'is_not', 'is_empty', 'is_not_empty'],
  pipeline: ['is', 'is_not'], stage: ['is', 'is_not'], opp_status: ['is', 'is_not'],
};
function opsFor(type) {
  if (['text', 'textarea', 'phone', 'email', 'url'].includes(type)) return OPS_BY_TYPE.text;
  if (type === 'checkbox') return OPS_BY_TYPE.bool;
  return OPS_BY_TYPE[type] || OPS_BY_TYPE.text;
}
const NO_VALUE_OPS = ['is_empty', 'is_not_empty'];
const NON_EDITABLE = ['tags', 'dnd', 'email_dnd', 'replied', 'has_appointment', 'created_at', 'updated_at', 'last_activity_at', 'pipeline', 'opportunity_stage', 'opportunity_status'];
function opLabel(op, type) {
  if (type === 'tags' && op === 'is_empty') return 'Has no tags';
  if (type === 'tags' && op === 'is_not_empty') return 'Has any tag';
  return S.operators[op] || op;
}
function condText(c) {
  const f = fieldDef(c.field); const type = f?.type || 'text';
  let v = c.value;
  if (type === 'bool' || type === 'checkbox') v = ['1', 'true', 'yes'].includes(String(v).toLowerCase()) ? 'Yes' : 'No';
  if (type === 'pipeline') v = S.pipelines.find((p) => String(p.id) === String(v))?.name || v;
  if (type === 'stage') S.pipelines.forEach((p) => p.stages.forEach((s) => { if (String(s.id) === String(c.value)) v = `${p.name} / ${s.name}`; }));
  return `${f ? f.label : c.field} ${opLabel(c.operator, type).toLowerCase()}${NO_VALUE_OPS.includes(c.operator) ? '' : ' "' + v + '"'}`;
}

function contactsSubTabs(active) {
  return `<div class="tabs"><a class="tab ${active === 'list' ? 'active' : ''}" href="#/contacts">${ic('users')}Contacts</a><a class="tab ${active === 'bulk' ? 'active' : ''}" href="#/contacts/bulk">${ic('layers')}Bulk Actions</a></div>`;
}
async function pageContacts(args) {
  if (args[0] === 'bulk') return pageBulkActions();
  if (args[0] && /^\d+$/.test(args[0])) setTimeout(() => openContact(Number(args[0])), 0);
  $('#topbar-right').innerHTML = `<button class="btn-sec" onclick="openImport()">${ic('upload')}Import</button><button class="btn-sec" onclick="exportContacts()">${ic('download')}Export</button><button onclick="openContactForm()">${ic('plus')}Add Contact</button>`;
  $('#page').innerHTML = `${contactsSubTabs('list')}<div class="card">
    <div class="list-tabs" id="list-tabs"></div>
    <div class="toolbar">
      <div class="search-wrap">${ic('search')}<input type="search" id="c-q" placeholder="Search name, phone, email, company…" value="${esc(CS.q)}"></div>
      <button class="btn-sec" id="c-filter-btn" onclick="toggleFilters()">${ic('filter')}<span>Filters</span></button>
      <button class="btn-sec" onclick="openColumns()">${ic('columns')}Columns</button>
      <button class="btn-sec" onclick="openDuplicates()">${ic('copy')}Duplicates</button>
      <span class="grow"></span>
      <span id="c-savebtn"></span>
    </div>
    <div id="c-filter-panel"></div>
    <div class="filter-pills" id="c-pills"></div>
    <div id="c-bulk"></div>
    <div class="table-wrap"><table><thead id="c-head"></thead><tbody id="c-body"><tr><td class="empty">Loading…</td></tr></tbody></table></div>
    <div class="pager" id="c-pager"></div></div>`;
  $('#c-q').addEventListener('input', debounce((e) => { CS.q = e.target.value; CS.page = 1; clearSelection(); loadContacts(); }, 300));
  renderListTabs();
  renderFilterPanel();
  await loadContacts();
}
function renderListTabs() {
  const el = $('#list-tabs'); if (!el) return;
  el.innerHTML = `<span class="list-tab ${!CS.listId ? 'active' : ''}" onclick="selectList('')">All contacts</span>` +
    S.smartLists.map((l) => `<span class="list-tab ${CS.listId === l.id ? 'active' : ''}" onclick="selectList('${esc(l.id)}')">${esc(l.name)}<span class="cnt">${l.contact_count.toLocaleString()}</span></span>`).join('') +
    (CS.listId ? `<button class="icon-btn" title="Rename" onclick="renameList()">${ic('edit')}</button><button class="icon-btn" title="Delete list" onclick="deleteList()">${ic('trash')}</button>` : '');
}
function selectList(id) {
  CS.listId = id; CS.page = 1; clearSelection();
  const l = S.smartLists.find((x) => x.id === id);
  if (l) {
    CS.conditions = JSON.parse(JSON.stringify(l.filters.conditions || []));
    CS.match = l.filters.match || 'all'; CS.q = l.filters.q || '';
    if (l.filters.columns && l.filters.columns.length) localStorage.setItem(colsKey(), JSON.stringify(l.filters.columns));
  } else { CS.conditions = []; CS.match = 'all'; CS.q = ''; }
  const q = $('#c-q'); if (q) q.value = CS.q;
  CS.draft = JSON.parse(JSON.stringify(CS.conditions));
  renderListTabs(); renderFilterPanel(); loadContacts();
}
function toggleFilters() { CS.showFilters = !CS.showFilters; if (CS.showFilters) { CS.draft = JSON.parse(JSON.stringify(CS.conditions)); if (!CS.draft.length) CS.draft.push({ field: 'tags', operator: 'has_tag', value: '' }); } renderFilterPanel(); }
function fieldOptions(selected, opts = {}) {
  const groups = {};
  S.fields.forEach((f) => { if (opts.exclude && opts.exclude.includes(f.key)) return; (groups[f.group] = groups[f.group] || []).push(f); });
  return Object.entries(groups).map(([g, fs]) => `<optgroup label="${esc(g)}">${fs.map((f) => `<option value="${esc(f.key)}" ${f.key === selected ? 'selected' : ''}>${esc(f.label)}</option>`).join('')}</optgroup>`).join('');
}
function valueInput(cond, i, prefix = 'draft') {
  const f = fieldDef(cond.field); const type = f?.type || 'text';
  const on = `oninput="${prefix}SetVal(${i},this.value)" onchange="${prefix}SetVal(${i},this.value)"`;
  if (NO_VALUE_OPS.includes(cond.operator)) return '<span class="muted small">—</span>';
  if (type === 'pipeline') return `<select ${on}><option value="">Choose pipeline…</option>${S.pipelines.map((p) => `<option value="${p.id}" ${String(p.id) === String(cond.value) ? 'selected' : ''}>${esc(p.name)}</option>`).join('')}</select>`;
  if (type === 'stage') return `<select ${on}><option value="">Choose stage…</option>${S.pipelines.map((p) => `<optgroup label="${esc(p.name)}">${p.stages.map((s) => `<option value="${s.id}" ${String(s.id) === String(cond.value) ? 'selected' : ''}>${esc(s.name)}</option>`).join('')}</optgroup>`).join('')}</select>`;
  if (type === 'opp_status') return `<select ${on}><option value="">Choose…</option>${['open', 'won', 'lost', 'abandoned'].map((s) => `<option ${s === cond.value ? 'selected' : ''}>${s}</option>`).join('')}</select>`;
  if (type === 'tags') return `<select ${on}><option value="">Choose tag…</option>${S.tags.map((t) => `<option ${t.name.toLowerCase() === String(cond.value).toLowerCase() ? 'selected' : ''}>${esc(t.name)}</option>`).join('')}</select>`;
  if (type === 'bool' || type === 'checkbox') { if (cond.value === '' || cond.value == null) cond.value = 'true'; return `<select ${on}><option value="true" ${['1', 'true', 'yes'].includes(String(cond.value).toLowerCase()) ? 'selected' : ''}>Yes</option><option value="false" ${['0', 'false', 'no'].includes(String(cond.value).toLowerCase()) ? 'selected' : ''}>No</option></select>`; }
  if (type === 'dropdown' && f.options?.length) return `<select ${on}><option value="">Choose…</option>${f.options.map((o) => `<option ${o === cond.value ? 'selected' : ''}>${esc(o)}</option>`).join('')}</select>`;
  if (['in_last_days', 'more_than_days_ago'].includes(cond.operator)) return `<input type="number" min="0" placeholder="Days" value="${esc(cond.value)}" ${on}>`;
  if (type === 'date' || ['before', 'after'].includes(cond.operator)) return `<input type="date" value="${esc(cond.value)}" ${on}>`;
  if (type === 'number' || ['gt', 'lt'].includes(cond.operator)) return `<input type="number" step="any" value="${esc(cond.value)}" ${on}>`;
  return `<input value="${esc(cond.value)}" placeholder="Value" ${on}>`;
}
function renderFilterPanel() {
  const panel = $('#c-filter-panel'); if (!panel) return;
  const btn = $('#c-filter-btn');
  if (btn) btn.innerHTML = `${ic('filter')}<span>Filters${CS.conditions.length ? ' (' + CS.conditions.length + ')' : ''}</span>`;
  if (!CS.showFilters) { panel.innerHTML = ''; } else {
    panel.innerHTML = `<div class="filter-panel">
      <div class="row" style="margin-bottom:10px"><span class="muted small">Show contacts that match</span><select style="width:auto" onchange="CS.match=this.value">${['all', 'any'].map((m) => `<option value="${m}" ${CS.match === m ? 'selected' : ''}>${m === 'all' ? 'ALL' : 'ANY'}</option>`).join('')}</select><span class="muted small">of these filters:</span></div>
      ${CS.draft.map((c, i) => { const type = fieldDef(c.field)?.type || 'text'; return `<div class="filter-row">
        <select onchange="draftSetField(${i},this.value)">${fieldOptions(c.field)}</select>
        <select onchange="draftSetOp(${i},this.value)">${opsFor(type).map((o) => `<option value="${o}" ${o === c.operator ? 'selected' : ''}>${esc(opLabel(o, type))}</option>`).join('')}</select>
        <div>${valueInput(c, i)}</div>
        <button class="icon-btn" onclick="CS.draft.splice(${i},1);renderFilterPanel()">✕</button></div>`; }).join('')}
      <div class="row"><button class="btn-sec btn-sm" onclick="CS.draft.push({field:'tags',operator:'has_tag',value:''});renderFilterPanel()">+ Add filter</button><span class="grow"></span>
      <button class="btn-sec btn-sm" onclick="clearFilters()">Clear all</button><button class="btn-sm" onclick="applyFilters()">Apply filters</button></div></div>`;
  }
  const pills = $('#c-pills');
  pills.innerHTML = CS.conditions.length ? `<span class="muted small">${CS.match === 'any' ? 'Any of' : 'All of'}:</span>` + CS.conditions.map((c) => `<span class="fpill">${esc(condText(c))}</span>`).join('') + ` <button class="btn-link small" onclick="clearFilters()">clear</button>` : '';
  const sb = $('#c-savebtn');
  if (sb) {
    const active = CS.conditions.length || CS.q;
    const cur = S.smartLists.find((l) => l.id === CS.listId);
    const dirty = cur && (JSON.stringify(cur.filters.conditions) !== JSON.stringify(CS.conditions) || cur.filters.match !== CS.match || (cur.filters.q || '') !== CS.q);
    sb.innerHTML = (cur && dirty ? `<button class="btn-sm" onclick="updateList()">Save changes to "${esc(cur.name)}"</button> ` : '') + (active ? `<button class="btn-sec btn-sm" onclick="saveList()">${ic('star')}Save as Smart List</button>` : '');
  }
}
function draftSetField(i, key) { const type = fieldDef(key)?.type || 'text'; CS.draft[i] = { field: key, operator: opsFor(type)[0], value: '' }; renderFilterPanel(); }
function draftSetOp(i, op) { CS.draft[i].operator = op; if (['in_last_days', 'more_than_days_ago', 'before', 'after'].includes(op)) CS.draft[i].value = ''; renderFilterPanel(); }
function draftSetVal(i, v) { CS.draft[i].value = v; }
function applyFilters() {
  const bad = CS.draft.find((c) => !NO_VALUE_OPS.includes(c.operator) && String(c.value ?? '').trim() === '' && !['bool', 'checkbox'].includes(fieldDef(c.field)?.type));
  if (bad) { toast(`Enter a value for "${fieldDef(bad.field)?.label || bad.field}"`, 'err'); return; }
  CS.conditions = JSON.parse(JSON.stringify(CS.draft)); CS.page = 1; clearSelection(); CS.showFilters = false; renderFilterPanel(); loadContacts();
}
function clearFilters() { CS.conditions = []; CS.draft = []; CS.q = ''; const q = $('#c-q'); if (q) q.value = ''; CS.page = 1; clearSelection(); renderFilterPanel(); loadContacts(); }
function filterSpec() { return { filters: CS.conditions, match: CS.match, q: CS.q }; }
function qs(obj) { return new URLSearchParams(Object.entries(obj).map(([k, v]) => [k, typeof v === 'object' ? JSON.stringify(v) : String(v)])).toString(); }
async function loadContacts() {
  const body = $('#c-body'); if (!body) return;
  const d = await act(() => api('/contacts?' + qs({ ...filterSpec(), page: CS.page, per_page: CS.per_page, sort: CS.sort, dir: CS.dir })));
  if (!d) { body.innerHTML = '<tr><td class="empty">Could not load contacts</td></tr>'; return; }
  CS.rows = d.contacts; CS.total = d.total;
  const cols = getCols();
  const sortIco = (k) => CS.sort === k ? (CS.dir === 'asc' ? ' ▲' : ' ▼') : '';
  const sortable = (k) => k !== 'tags' && k !== 'replied';
  $('#c-head').innerHTML = `<tr><th class="cb"><input type="checkbox" id="c-all" onchange="togglePage(this.checked)"></th><th class="sortable" onclick="sortBy('name')">Name${sortIco('name')}</th>${cols.map((k) => `<th class="${sortable(k) ? 'sortable' : ''}" ${sortable(k) ? `onclick="sortBy('${esc(k)}')"` : ''}>${esc(fieldLabel(k))}${sortIco(k)}</th>`).join('')}</tr>`;
  body.innerHTML = d.contacts.length ? d.contacts.map((c) => `<tr>
    <td class="cb"><input type="checkbox" class="c-check" value="${c.id}" ${CS.selectAll || CS.selected.has(c.id) ? 'checked' : ''} onchange="toggleOne(${c.id},this.checked)"></td>
    <td><span class="link" onclick="openContact(${c.id})">${esc(displayName(c))}</span>${c.dnd ? ' <span class="pill st-failed" title="Do not disturb">DND</span>' : ''}${c.company_name ? `<div class="muted small">${esc(c.company_name)}</div>` : ''}</td>
    ${cols.map((k) => `<td class="trunc">${cellValue(c, k)}</td>`).join('')}</tr>`).join('')
    : `<tr><td colspan="${cols.length + 2}" class="empty">${CS.conditions.length || CS.q ? 'No contacts match these filters' : 'No contacts yet — add one or import a CSV'}</td></tr>`;
  const from = d.total ? (CS.page - 1) * CS.per_page + 1 : 0, to = Math.min(CS.page * CS.per_page, d.total);
  const pages = Math.max(1, Math.ceil(d.total / CS.per_page));
  $('#c-pager').innerHTML = `<span class="muted">Showing ${from.toLocaleString()}–${to.toLocaleString()} of <b>${d.total.toLocaleString()}</b></span>
    <div class="row"><select onchange="CS.per_page=+this.value;CS.page=1;loadContacts()">${[25, 50, 100, 250, 500].map((n) => `<option ${n === CS.per_page ? 'selected' : ''}>${n}</option>`).join('')}</select><span class="muted small">per page</span>
    <button class="btn-sec btn-sm" ${CS.page <= 1 ? 'disabled' : ''} onclick="CS.page--;loadContacts()">‹ Prev</button><span class="small">Page ${CS.page} / ${pages}</span><button class="btn-sec btn-sm" ${CS.page >= pages ? 'disabled' : ''} onclick="CS.page++;loadContacts()">Next ›</button></div>`;
  renderBulk(); renderFilterPanel();
}
function cellValue(c, k) {
  if (k === 'tags') return (c.tag_list || []).map(tagHtml).join('');
  if (k === 'phone') return esc(fmtPhone(c.phone));
  if (k === 'dnd' || k === 'email_dnd') return c[k] ? 'Yes' : 'No';
  if (['created_at', 'updated_at', 'last_activity_at'].includes(k)) return fmtDate(c[k]);
  if (k === 'date_of_birth') return fmtDate(c[k], false);
  if (k.startsWith('cf.')) {
    const key = k.slice(3); const f = fieldDef(k); const v = (c.custom_fields || {})[key];
    if (f?.type === 'checkbox') return v ? '✓' : '';
    if (f?.type === 'date') return fmtDate(v, false);
    return esc(v ?? '');
  }
  return esc(c[k] ?? '');
}
function sortBy(k) { if (CS.sort === k) CS.dir = CS.dir === 'asc' ? 'desc' : 'asc'; else { CS.sort = k; CS.dir = ['created_at', 'updated_at', 'last_activity_at'].includes(k) ? 'desc' : 'asc'; } loadContacts(); }
function clearSelection() { CS.selected = new Set(); CS.selectAll = false; }
function togglePage(on) { CS.selectAll = false; CS.rows.forEach((r) => on ? CS.selected.add(r.id) : CS.selected.delete(r.id)); $$('.c-check').forEach((el) => { el.checked = on; }); renderBulk(); }
function toggleOne(id, on) { if (CS.selectAll) { CS.selectAll = false; CS.rows.forEach((r) => CS.selected.add(r.id)); } on ? CS.selected.add(id) : CS.selected.delete(id); renderBulk(); }
function selCount() { return CS.selectAll ? CS.total : CS.selected.size; }
function selPayload() { return CS.selectAll ? { select_all: true, ...filterSpec() } : { contact_ids: [...CS.selected] }; }
function renderBulk() {
  const el = $('#c-bulk'); if (!el) return;
  const n = selCount();
  const all = $('#c-all'); if (all) all.checked = CS.rows.length > 0 && CS.rows.every((r) => CS.selectAll || CS.selected.has(r.id));
  if (!n) { el.innerHTML = ''; return; }
  const pageAll = CS.rows.length && CS.rows.every((r) => CS.selected.has(r.id));
  el.innerHTML = `<div class="bulkbar"><span class="count">${ic('check')}${n.toLocaleString()} selected</span>
    ${!CS.selectAll && pageAll && CS.total > CS.rows.length ? `<button class="btn-link small" onclick="CS.selectAll=true;renderBulk()">Select all ${CS.total.toLocaleString()}</button>` : ''}
    <button class="btn-link small" onclick="clearSelection();loadContacts()">Clear</button><span class="sep"></span>
    <button class="btn-sm" onclick="bulkSms()">${ic('sms')}Send SMS</button>
    <button class="btn-sec btn-sm" onclick="bulkEmail()">${ic('mail')}Send Email</button>
    <button class="btn-sec btn-sm" onclick="bulkWorkflow()">${ic('workflow')}Add to Workflow</button>
    <button class="btn-sec btn-sm" onclick="bulkReview()">${ic('star')}Request review</button>
    <button class="btn-sec btn-sm" onclick="bulkTag('add_tag')">${ic('tag')}Add Tag</button>
    <button class="btn-sec btn-sm" onclick="bulkPipeline()">${ic('kanban')}Add to Pipeline</button>
    <button class="btn-sec btn-sm" data-pop onclick="bulkMore(this)">${ic('more')}More</button></div>`;
}
function bulkMore(btn) {
  const n = selCount();
  const item = (icon, label, fn, cls = '') => `<div class="menu-item ${cls}" onclick="closePopover();${fn}">${ic(icon)}${label}</div>`;
  const el = openPopover(btn, `<div class="menu">
    ${item('tag', 'Remove tag', "bulkTag('remove_tag')")}
    ${item('workflow', 'Remove from workflow', 'bulkRemoveWorkflow()')}
    ${item('edit', 'Edit a field', 'bulkUpdateField()')}
    <div class="menu-sep"></div>
    ${item('belloff', 'Turn DND on', 'bulkDnd(1)')}${item('check', 'Turn DND off', 'bulkDnd(0)')}
    ${!CS.selectAll && n >= 2 && n <= 20 ? item('merge', 'Merge contacts', 'mergeSelected()') : ''}
    ${item('download', 'Export selected', 'exportContacts(true)')}
    <div class="menu-sep"></div>
    ${item('trash', 'Delete contacts', 'bulkDelete()', 'danger')}</div>`);
  el.style.width = '230px';
}
function bulkEmail() { openCampaignModal({ channel: 'email', audience: { type: 'selection', payload: selPayload(), count: selCount() } }); }
async function bulkRemoveWorkflow() {
  const d = await act(() => api('/workflows')); if (!d) return;
  openModal(`${modalHead(`Remove ${selCount().toLocaleString()} contacts from a workflow`)}
  ${d.workflows.length ? `<div class="fg"><label>Workflow</label><select id="brw-wf">${d.workflows.map((w) => `<option value="${esc(w.id)}">${esc(w.name)}</option>`).join('')}</select></div><div class="hint">Stops any remaining steps for these contacts. History is kept.</div>` : '<div class="empty">No workflows yet.</div>'}
  <div class="modal-foot"><button class="btn-sec" onclick="closeModal(this)">Cancel</button>${d.workflows.length ? '<button id="brw-go">Remove</button>' : ''}</div>`);
  if (d.workflows.length) $('#brw-go').onclick = async (e) => { if (await bulkRun({ action: 'remove_from_workflow', workflow_id: $('#brw-wf').value }, (r) => `Removed ${r.removed.toLocaleString()} active contacts from the workflow`)) closeModal(e.target); };
}
async function bulkPipeline() {
  await refreshPipelines();
  if (!S.pipelines.length) return toast('Create a pipeline first', 'err');
  openModal(`${modalHead(`Add ${selCount().toLocaleString()} contacts to a pipeline`)}
  <div class="grid2"><div class="fg"><label>Pipeline</label><select id="bp-pipe" onchange="bpStages()">${S.pipelines.map((p) => `<option value="${p.id}">${esc(p.name)}</option>`).join('')}</select></div>
  <div class="fg"><label>Stage</label><select id="bp-stage"></select></div></div>
  <div class="grid2"><div class="fg"><label>Deal value (optional)</label><input id="bp-value" type="number" step="any" placeholder="0"></div><div class="fg"><label>Status</label><select id="bp-status"><option value="">Open / keep current</option>${['open', 'won', 'lost', 'abandoned'].map((s) => `<option>${s}</option>`).join('')}</select></div></div>
  <div class="hint">Creates an opportunity for each contact. Contacts already in this pipeline are moved to the chosen stage instead of duplicated.</div>
  <div class="modal-foot"><button class="btn-sec" onclick="closeModal(this)">Cancel</button><button id="bp-go">Add to pipeline</button></div>`);
  bpStages();
  $('#bp-go').onclick = async (e) => { if (await bulkRun({ action: 'add_to_pipeline', pipeline_id: +$('#bp-pipe').value, stage_id: +$('#bp-stage').value, value: $('#bp-value').value, status: $('#bp-status').value }, (r) => `Added ${r.updated.toLocaleString()} contacts to the pipeline`)) { closeModal(e.target); refreshPipelines(); } };
}
function bpStages() { const p = S.pipelines.find((x) => String(x.id) === $('#bp-pipe').value); $('#bp-stage').innerHTML = (p ? p.stages : []).map((s) => `<option value="${s.id}">${esc(s.name)}</option>`).join(''); }

// ---------- Contacts → Bulk Actions (history) ----------
const BA = { kind: '' };
async function pageBulkActions() {
  $('#topbar-right').innerHTML = `<button class="btn-sec" onclick="openImport()">${ic('upload')}Import</button><button onclick="location.hash='#/contacts'">${ic('users')}Select contacts</button>`;
  $('#page').innerHTML = `${contactsSubTabs('bulk')}<div class="card"><div class="card-head"><div class="list-tabs" style="margin:0">${[['', 'All'], ['import', 'Imports'], ['campaign', 'Campaigns'], ['bulk', 'Bulk edits']].map(([k, l]) => `<span class="list-tab ${BA.kind === k ? 'active' : ''}" onclick="BA.kind='${k}';pageBulkActions()">${l}</span>`).join('')}</div>
    <button class="btn-sec btn-sm" onclick="loadBulkActions()">${ic('refresh')}Refresh</button></div><div id="ba-list"><div class="empty">Loading…</div></div></div>`;
  await loadBulkActions();
  S.timers.push(setInterval(() => { if (BA.running && location.hash.startsWith('#/contacts/bulk')) loadBulkActions(); }, 4000));
}
async function loadBulkActions() {
  const d = await act(() => api('/bulk-actions?' + qs({ kind: BA.kind }))); if (!d || !$('#ba-list')) return;
  BA.rows = d.actions;
  BA.running = d.actions.some((a) => ['running', 'sending', 'processing', 'queued'].includes(a.status));
  const icon = { import: 'upload', campaign: 'send', bulk: 'layers' };
  $('#ba-list').innerHTML = d.actions.length ? `<div class="table-wrap" style="max-height:none;min-height:0"><table><thead><tr><th>Action</th><th>Status</th><th style="width:200px">Progress</th><th>Results</th><th>By</th><th>When</th><th></th></tr></thead><tbody>${d.actions.map((a, i) => {
    const pct = a.total ? Math.round(100 * (a.processed || 0) / a.total) : 100;
    const res = a.kind === 'import' ? esc(a.detail) : a.kind === 'campaign' ? `${a.succeeded.toLocaleString()} sent${a.failed ? ` · ${a.failed} failed` : ''}${a.skipped ? ` · ${a.skipped} skipped` : ''}` : `${a.succeeded.toLocaleString()} of ${a.total.toLocaleString()}${a.skipped ? ` · ${a.skipped} unchanged` : ''}`;
    const open = a.kind === 'campaign' ? `<button class="btn-sec btn-sm" onclick="campStats('${esc(a.id)}')">Stats</button>` : a.kind === 'import' && a.errors && a.errors.length ? `<button class="btn-sec btn-sm" onclick="baErrors(${i})">Skipped rows</button>` : '';
    return `<tr><td><div class="row" style="flex-wrap:nowrap;gap:10px"><span class="ba-ico ba-${a.kind}">${ic(icon[a.kind])}</span><div class="grow"><b>${esc(a.title)}</b>${a.kind === 'campaign' && a.detail ? `<div class="muted small trunc" style="max-width:340px">${esc(a.detail)}</div>` : ''}</div></div></td>
      <td>${pill(a.status)}</td><td><div class="row" style="flex-wrap:nowrap;gap:8px"><div class="progress grow"><div style="width:${pct}%"></div></div><span class="small muted">${pct}%</span></div></td>
      <td class="small">${res}</td><td class="small muted">${esc(a.user || '')}</td><td class="small">${fmtDate(a.created_at)}</td><td>${open}</td></tr>`; }).join('')}</tbody></table></div>`
    : `<div class="empty">No bulk actions yet.<div class="small" style="margin-top:6px">Select contacts on the Contacts tab, then send an SMS/email, add them to a workflow, tag them, or add them to a pipeline. Imports and campaigns show up here too.</div></div>`;
}
function baErrors(i) {
  const a = BA.rows[i];
  openModal(`${modalHead('Skipped rows')}<div class="table-wrap" style="max-height:60vh"><table><thead><tr><th>Row</th><th>Reason</th></tr></thead><tbody>${a.errors.map((e) => `<tr><td>${esc(e.row ?? '')}</td><td>${esc(e.error || e.reason || JSON.stringify(e))}</td></tr>`).join('')}</tbody></table></div>`);
}
async function bulkRun(body, msg) {
  const r = await act(() => post('/contacts/bulk', { ...selPayload(), ...body }));
  if (r) { toast(msg(r)); clearSelection(); await Promise.all([refreshTags(), refreshLists()]); renderListTabs(); loadContacts(); }
  return r;
}
async function refreshLists() { S.smartLists = (await api('/smart-lists')).smart_lists; }
function bulkTag(action) {
  openModal(`${modalHead(action === 'add_tag' ? `Add tags to ${selCount().toLocaleString()} contacts` : `Remove tags from ${selCount().toLocaleString()} contacts`)}
  <div class="fg"><label>Tags (comma separated)</label><input id="bt-tags" list="tag-dl" placeholder="hot lead, roofing"><datalist id="tag-dl">${S.tags.map((t) => `<option value="${esc(t.name)}">`).join('')}</datalist></div>
  ${action === 'add_tag' ? '<div class="hint">New tags are created automatically. Workflows with a "Tag Added" trigger will run for these contacts.</div>' : ''}
  <div class="modal-foot"><button class="btn-sec" onclick="closeModal(this)">Cancel</button><button id="bt-go">${action === 'add_tag' ? 'Add tags' : 'Remove tags'}</button></div>`);
  $('#bt-go').onclick = async (e) => { const tags = $('#bt-tags').value.trim(); if (!tags) return toast('Enter a tag', 'err'); if (await bulkRun({ action, tags }, (r) => `${action === 'add_tag' ? 'Tagged' : 'Updated'} ${(r.tagged ?? r.untagged ?? 0).toLocaleString()} contacts`)) closeModal(e.target); };
}
async function bulkDnd(v) { if (!v || confirm(`Turn on Do-Not-Disturb for ${selCount().toLocaleString()} contacts? They will not receive SMS or email.`)) await bulkRun({ action: 'dnd', dnd: v }, (r) => `DND ${v ? 'on' : 'off'} for ${r.updated.toLocaleString()} contacts`); }
async function bulkDelete() {
  const n = selCount();
  if (!confirm(`Permanently delete ${n.toLocaleString()} contacts, including their conversations, notes and tasks?`)) return;
  if (n > 50 && prompt(`Type DELETE to confirm deleting ${n.toLocaleString()} contacts`) !== 'DELETE') return;
  await bulkRun({ action: 'delete' }, (r) => `Deleted ${r.deleted.toLocaleString()} contacts`);
}
async function bulkWorkflow() {
  const d = await act(() => api('/workflows')); if (!d) return;
  const live = d.workflows.filter((w) => w.status === 'published');
  openModal(`${modalHead(`Add ${selCount().toLocaleString()} contacts to a workflow`)}
  ${live.length ? `<div class="fg"><label>Workflow</label><select id="bw-wf">${live.map((w) => `<option value="${esc(w.id)}">${esc(w.name)}</option>`).join('')}</select></div><div class="hint">Contacts already in the workflow (or who finished it, unless re-entry is allowed) are skipped.</div>` : '<div class="empty">No published workflows. Publish one first.</div>'}
  <div class="modal-foot"><button class="btn-sec" onclick="closeModal(this)">Cancel</button>${live.length ? '<button id="bw-go">Enroll</button>' : ''}</div>`);
  if (live.length) $('#bw-go').onclick = async (e) => { if (await bulkRun({ action: 'add_to_workflow', workflow_id: $('#bw-wf').value }, (r) => `Enrolled ${r.enrolled.toLocaleString()} contacts${r.already ? ` (${r.already} skipped — already enrolled)` : ''}`)) closeModal(e.target); };
}
function bulkUpdateField() {
  openModal(`${modalHead(`Edit a field on ${selCount().toLocaleString()} contacts`)}
  <div class="fg"><label>Field</label><select id="bu-field">${fieldOptions('source', { exclude: NON_EDITABLE.concat(['name']) })}</select></div>
  <div class="fg"><label>New value (leave blank to clear)</label><input id="bu-val"></div>
  <div class="modal-foot"><button class="btn-sec" onclick="closeModal(this)">Cancel</button><button id="bu-go">Update</button></div>`);
  $('#bu-go').onclick = async (e) => { if (await bulkRun({ action: 'update_field', field: $('#bu-field').value, value: $('#bu-val').value }, (r) => `Updated ${r.updated.toLocaleString()} contacts`)) closeModal(e.target); };
}
function bulkSms() { openCampaignModal({ audience: { type: 'selection', payload: selPayload(), count: selCount() } }); }
function exportContacts(selectionOnly) {
  let q;
  if (selectionOnly && !CS.selectAll) q = 'ids=' + [...CS.selected].join(',');
  else q = qs(filterSpec());
  location.href = '/api/contacts/export?' + q;
}
function openColumns() {
  const cols = getCols();
  const choices = S.fields.filter((f) => !['name', 'pipeline', 'opportunity_stage', 'opportunity_status', 'has_appointment', 'replied'].includes(f.key));
  openModal(`${modalHead('Table columns')}<div class="hint" style="margin-bottom:10px">Pick which fields show in the contacts table. Name is always shown.</div>
  <div class="grid3">${choices.map((f) => `<label class="check"><input type="checkbox" value="${esc(f.key)}" class="col-cb" ${cols.includes(f.key) ? 'checked' : ''}> ${esc(f.label)}</label>`).join('')}</div>
  <div class="modal-foot"><button class="btn-sec" onclick="localStorage.removeItem(colsKey());closeModal(this);loadContacts()">Reset</button><button id="col-go">Apply</button></div>`);
  $('#col-go').onclick = (e) => {
    const sel = $$('.col-cb').filter((x) => x.checked).map((x) => x.value);
    const ordered = [...cols.filter((c) => sel.includes(c)), ...sel.filter((c) => !cols.includes(c))];
    localStorage.setItem(colsKey(), JSON.stringify(ordered)); closeModal(e.target); loadContacts();
  };
}
async function saveList() {
  const name = prompt('Name this smart list:'); if (!name) return;
  const r = await act(() => post('/smart-lists', { name, filters: { conditions: CS.conditions, match: CS.match, q: CS.q, columns: getCols() } }), 'Smart list saved');
  if (r) { await refreshLists(); CS.listId = r.id; renderListTabs(); renderFilterPanel(); }
}
async function updateList() {
  if (await act(() => patch(`/smart-lists/${CS.listId}`, { filters: { conditions: CS.conditions, match: CS.match, q: CS.q, columns: getCols() } }), 'Smart list updated')) { await refreshLists(); renderListTabs(); renderFilterPanel(); }
}
async function renameList() {
  const l = S.smartLists.find((x) => x.id === CS.listId); if (!l) return;
  const name = prompt('Rename smart list:', l.name); if (!name) return;
  if (await act(() => patch(`/smart-lists/${l.id}`, { name }))) { await refreshLists(); renderListTabs(); }
}
async function deleteList() {
  const l = S.smartLists.find((x) => x.id === CS.listId); if (!l || !confirm(`Delete smart list "${l.name}"? (Contacts are not deleted.)`)) return;
  if (await act(() => del(`/smart-lists/${l.id}`), 'Smart list deleted')) { await refreshLists(); selectList(''); }
}

// ----- contact form (create / edit) -----
function stdInput(key, val, prefix) {
  const f = S.fields.find((x) => x.key === key) || { type: 'text' };
  const type = { email: 'email', phone: 'tel', date: 'date', url: 'url' }[f.type] || 'text';
  return `<input id="${prefix}-${key}" type="${type}" value="${esc(val ?? '')}">`;
}
function cfInput(def, val, prefix) {
  const id = `${prefix}-cf-${def.field_key}`;
  const v = val ?? '';
  switch (def.field_type) {
    case 'textarea': return `<textarea id="${id}" rows="2">${esc(v)}</textarea>`;
    case 'number': return `<input id="${id}" type="number" step="any" value="${esc(v)}">`;
    case 'date': return `<input id="${id}" type="date" value="${esc(v)}">`;
    case 'checkbox': return `<label class="check"><input id="${id}" type="checkbox" ${v ? 'checked' : ''}> Yes</label>`;
    case 'dropdown': return `<select id="${id}"><option value=""></option>${(def.options || []).map((o) => `<option ${o === v ? 'selected' : ''}>${esc(o)}</option>`).join('')}${v && !(def.options || []).includes(v) ? `<option selected>${esc(v)}</option>` : ''}</select>`;
    case 'phone': return `<input id="${id}" type="tel" value="${esc(v)}">`;
    case 'email': return `<input id="${id}" type="email" value="${esc(v)}">`;
    case 'url': return `<input id="${id}" type="url" value="${esc(v)}">`;
    default: return `<input id="${id}" value="${esc(v)}">`;
  }
}
const FORM_LAYOUT = [['first_name', 'last_name'], ['phone', 'email'], ['company_name', 'website'], ['address1'], ['city', 'state'], ['postal_code', 'country'], ['date_of_birth', 'timezone'], ['source']];
function contactFields(c, prefix) {
  c = c || {};
  const lbl = (k) => esc(S.fields.find((f) => f.key === k)?.label || k);
  let html = FORM_LAYOUT.map((row) => `<div class="${row.length === 2 ? 'grid2' : ''}">${row.map((k) => `<div class="fg"><label>${lbl(k)}</label>${stdInput(k, c[k], prefix)}</div>`).join('')}</div>`).join('');
  if (S.cfDefs.length) html += `<div class="section-title">Custom fields</div>` + S.cfDefs.map((d) => `<div class="fg"><label>${esc(d.label)} <span class="muted mono" style="font-weight:400">{{contact.${esc(d.field_key)}}}</span></label>${cfInput(d, (c.custom_fields || {})[d.field_key], prefix)}</div>`).join('');
  return html;
}
function readContactFields(prefix) {
  const out = { custom_fields: {} };
  FORM_LAYOUT.flat().forEach((k) => { const el = document.getElementById(`${prefix}-${k}`); if (el) out[k] = el.value.trim(); });
  S.cfDefs.forEach((d) => { const el = document.getElementById(`${prefix}-cf-${d.field_key}`); if (el) out.custom_fields[d.field_key] = d.field_type === 'checkbox' ? (el.checked ? 1 : 0) : el.value; });
  return out;
}
function openContactForm() {
  openModal(`${modalHead('Add contact')}${contactFields({}, 'nc')}
  <div class="fg"><label>Tags (comma separated)</label><input id="nc-tags" list="tag-dl2"><datalist id="tag-dl2">${S.tags.map((t) => `<option value="${esc(t.name)}">`).join('')}</datalist></div>
  <div class="fg"><label>Note (optional)</label><textarea id="nc-note" rows="2"></textarea></div>
  <label class="check"><input type="checkbox" id="nc-dnd"> Do not disturb (never text/email)</label>
  <div class="modal-foot"><button class="btn-sec" onclick="closeModal(this)">Cancel</button><button id="nc-go">Create contact</button></div>`, 'wide');
  $('#nc-go').onclick = async (e) => {
    const body = { ...readContactFields('nc'), tags: $('#nc-tags').value, notes: $('#nc-note').value, dnd: $('#nc-dnd').checked ? 1 : 0, source: $('#nc-source').value || 'manual' };
    try {
      const r = await post('/contacts', body);
      toast('Contact created'); closeModal(e.target); await refreshTags(); if (location.hash.startsWith('#/contacts')) loadContacts(); openContact(r.id);
    } catch (err) {
      if (err.data?.duplicate_id) { if (confirm(err.message + '. Open the existing contact?')) { closeModal(e.target); openContact(err.data.duplicate_id); } } else toast(err.message, 'err');
    }
  };
}

// ----- contact detail -----
let CD = null;
async function openContact(id) {
  const d = await act(() => api(`/contacts/${id}`)); if (!d) return;
  const keep = CD && CD.contact && CD.contact.id === id ? { _tab: CD._tab, _ch: CD._ch } : {};
  CD = Object.assign(d, keep);
  const existing = $('#cd-modal');
  const html = contactDetailHtml(d);
  if (existing) existing.querySelector('.modal').innerHTML = html;
  else { const m = openModal(html, 'xwide'); m.id = 'cd-modal'; }
  showCdTab(CD._tab || 'conversation');
  if ($('#cd-ch-sms')) cdChannel();
  const th = $('#cd-thread'); if (th) th.scrollTop = th.scrollHeight;
}
function contactDetailHtml(d) {
  const c = d.contact;
  return `${modalHead(`${esc(displayName(c))} ${c.dnd ? '<span class="pill st-failed">DND</span>' : ''}`)}
  <div class="cd-layout"><div class="cd-side">
    <div class="section-title" style="margin-top:0">Tags</div>
    <div id="cd-tags">${d.tags.map((t) => `<span class="chip" style="background:${esc(t.color)}26;color:${esc(t.color)}">${esc(t.name)}<button data-tag="${esc(t.name)}" onclick="cdRemoveTag(this.dataset.tag)">✕</button></span>`).join('') || '<span class="muted small">No tags</span>'}</div>
    <div class="row" style="margin-top:6px"><input id="cd-newtag" list="tag-dl3" placeholder="Add tag…" class="grow" onkeydown="if(event.key==='Enter')cdAddTag()"><datalist id="tag-dl3">${S.tags.map((t) => `<option value="${esc(t.name)}">`).join('')}</datalist><button class="btn-sm" onclick="cdAddTag()">Add</button></div>
    <div class="section-title">Contact details</div>
    ${contactFields(c, 'cd')}
    <label class="check" style="margin-bottom:6px"><input type="checkbox" id="cd-dnd" ${c.dnd ? 'checked' : ''}> Do not disturb (blocks all SMS/email)</label>
    <label class="check" style="margin-bottom:12px"><input type="checkbox" id="cd-ednd" ${c.email_dnd ? 'checked' : ''}> Unsubscribed from email</label>
    <div class="row"><button onclick="cdSave()">Save changes</button><span class="grow"></span><button class="btn-danger btn-sm" onclick="cdDelete()">Delete contact</button></div>
    <div class="muted small" style="margin-top:10px">Created ${fmtDate(c.created_at)} · Source: ${esc(c.source)}<br>Updated ${fmtDate(c.updated_at)}${c.last_activity_at ? ' · Last activity ' + fmtDate(c.last_activity_at) : ''}</div>
  </div><div class="cd-main">
    <div class="tabs">${[['conversation', 'Conversation'], ['notes', `Notes (${d.notes.length})`], ['tasks', `Tasks (${d.tasks.filter((t) => !t.done).length})`], ['opps', `Opportunities (${d.opportunities.length})`], ['appts', `Appointments (${d.appointments.length})`], ['activity', 'Activity'], ['workflows', `Workflows (${d.workflows.length})`]].map(([k, l]) => `<div class="tab" data-tab="${k}" onclick="showCdTab('${k}')">${l}</div>`).join('')}</div>
    <div id="cd-tab-conversation" class="cd-tab">
      <div class="thread" id="cd-thread" style="max-height:44vh;min-height:200px">${d.messages.map(msgHtml).join('') || '<div class="empty">No messages yet</div>'}</div>
      <div class="row" style="margin:8px 0"><label class="check"><input type="radio" name="cd-ch" value="sms" ${CD._ch !== 'email' ? 'checked' : ''} onchange="CD._ch='sms';cdChannel()"> SMS</label><label class="check"><input type="radio" name="cd-ch" value="email" ${CD._ch === 'email' ? 'checked' : ''} onchange="CD._ch='email';cdChannel()"> Email</label></div>
      <div id="cd-ch-sms">${c.phone ? composer('cd-sms', '', { rows: 3, contactId: c.id, placeholder: 'Type a message… variables like {{contact.first_name}} work here too' }) + `<div class="row" style="margin-top:8px;justify-content:flex-end"><button onclick="cdSendSms(this)">Send SMS</button></div>` : '<div class="muted">Add a phone number to text this contact.</div>'}</div>
      <div id="cd-ch-email" style="display:none">${c.email ? `<div class="fg"><input id="cd-esub" placeholder="Subject"></div>` + composer('cd-email', '', { rows: 5, contactId: c.id, sms: false, noTemplates: true, placeholder: 'Write your email… an unsubscribe link is added automatically' }) + `<div class="row" style="margin-top:8px;justify-content:flex-end"><button onclick="cdSendEmail(this)">Send email</button></div>` : '<div class="muted">Add an email address to email this contact.</div>'}</div>
    </div>
    <div id="cd-tab-opps" class="cd-tab"><div class="row" style="margin-bottom:10px;justify-content:flex-end"><button class="btn-sm" onclick="openOppModal(null,{contact_id:${c.id},contact_name:${esc(JSON.stringify(displayName(c)))}})">${ic('plus')}Opportunity</button></div>
      ${d.opportunities.map((o) => `<div class="timeline-item"><div class="tl-ico">${ic('dollar')}</div><div class="grow"><span class="link" onclick="openOppModal(${o.id})">${esc(o.name)}</span> ${pill(o.status)}<div class="muted small">${esc(o.pipeline_name)} → ${esc(o.stage_name)} · ${money(o.value)}</div></div></div>`).join('') || '<div class="empty">No opportunities</div>'}</div>
    <div id="cd-tab-appts" class="cd-tab"><div class="row" style="margin-bottom:10px;justify-content:flex-end"><button class="btn-sm" onclick="openApptModal(null,{contact_id:${c.id},contact_name:${esc(JSON.stringify(displayName(c)))}})">${ic('plus')}Appointment</button></div>
      ${d.appointments.map((a) => `<div class="timeline-item"><div class="tl-ico">${ic('calendar')}</div><div class="grow"><b>${fmtDate(a.start_at)}</b> ${pill(a.status)}<div class="muted small">${esc(a.calendar_name)}${a.notes ? ' · ' + esc(a.notes) : ''}</div></div><button class="btn-sec btn-sm" onclick="openApptModal(${a.id})">Edit</button></div>`).join('') || '<div class="empty">No appointments</div>'}</div>
    <div id="cd-tab-notes" class="cd-tab"><textarea id="cd-note" rows="3" placeholder="Write a note…"></textarea><div class="row" style="margin:8px 0 14px;justify-content:flex-end"><button class="btn-sm" onclick="cdAddNote()">Add note</button></div>
      ${d.notes.map((n) => `<div class="note">${esc(n.body)}<div class="row muted small" style="margin-top:6px">${fmtDate(n.created_at)}<span class="grow"></span><button class="btn-link small" onclick="cdDeleteNote(${n.id})">delete</button></div></div>`).join('') || '<div class="empty">No notes</div>'}</div>
    <div id="cd-tab-tasks" class="cd-tab"><div class="row" style="margin-bottom:12px"><input id="cd-task" class="grow" placeholder="New task…"><input id="cd-task-due" type="datetime-local" style="width:auto"><button class="btn-sm" onclick="cdAddTask()">Add</button></div>
      ${d.tasks.map((t) => `<div class="timeline-item"><input type="checkbox" ${t.done ? 'checked' : ''} onchange="cdTaskDone(${t.id},this.checked)"><div class="grow" style="${t.done ? 'text-decoration:line-through;opacity:.6' : ''}">${esc(t.title)}<div class="muted small">${t.due_at ? 'Due ' + fmtDate(t.due_at) : 'No due date'}</div></div><button class="icon-btn" onclick="cdDeleteTask(${t.id})">${ic('trash')}</button></div>`).join('') || '<div class="empty">No tasks</div>'}</div>
    <div id="cd-tab-activity" class="cd-tab">${d.activity.map((a) => `<div class="timeline-item"><div class="tl-ico">${{ note: '📝', task: '✓', dnd: '🚫', sms_out: '➚', sms_in: '✉', sms_failed: '⚠', tag: '🏷', created: '＋', form: '☰', email_out: '@' }[a.type] || '•'}</div><div class="grow"><div style="white-space:pre-wrap">${esc(a.detail)}</div><div class="muted small">${esc(a.type.replace('_', ' '))} · ${fmtDate(a.created_at)}</div></div></div>`).join('') || '<div class="empty">No activity</div>'}</div>
    <div id="cd-tab-workflows" class="cd-tab">${d.workflows.map((w) => `<div class="timeline-item"><div class="grow"><b>${esc(w.workflow_name)}</b><div class="muted small">Enrolled ${fmtDate(w.enrolled_at)} · step ${w.current_step + 1}${w.next_run_at && w.status === 'active' ? ' · next step ' + fmtDate(w.next_run_at) : ''}</div></div>${pill(w.status)}</div>`).join('') || '<div class="empty">Not in any workflows</div>'}</div>
  </div></div>`;
}
const REPLY_CLASSES = { positive: ['Positive', 'ok'], negative: ['Negative', 'muted'], optout: ['Opt-out', 'danger'], wrong_contact: ['Wrong contact', 'warn'], question: ['Question', 'info'], auto_reply: ['Auto-reply', 'muted'], unknown: ['Unclassified', 'muted'] };
function msgHtml(m) {
  const failed = m.status === 'failed';
  const email = m.channel === 'email';
  let media = [];
  try { media = m.media ? JSON.parse(m.media) : []; } catch (e) { media = []; }
  const rc = REPLY_CLASSES[m.reply_class];
  const imgs = media.map((u) => `<a href="${esc(u)}" target="_blank" rel="noopener"><img class="msg-img" src="${esc(u)}" alt="Photo" loading="lazy"></a>`).join('');
  return `<div class="msg ${m.direction === 'inbound' ? 'in' : 'out'} ${failed ? 'failed' : ''}">${email ? `<div style="font-weight:700;margin-bottom:4px">✉ ${esc(m.subject)}</div>` : ''}${imgs}${esc(m.body)}<div class="msg-meta">${rc && m.direction === 'inbound' ? `<span class="rc rc-${rc[1]}">${rc[0]}</span> ` : ''}${email ? 'Email · ' : ''}${fmtDate(m.sent_at)}${email && m.opened_at ? ' · opened' : ''}${m.status === 'delivered' ? ' · ✓ delivered' : ''}${failed ? ' · FAILED: ' + esc(m.error || '') : ''}</div></div>`;
}
function cdChannel() { $('#cd-ch-sms').style.display = CD._ch === 'email' ? 'none' : ''; $('#cd-ch-email').style.display = CD._ch === 'email' ? '' : 'none'; }
async function cdSendEmail(btn) {
  const subject = $('#cd-esub').value.trim(), body = $('#cd-email').value.trim();
  if (!subject || !body) return toast('Enter a subject and message', 'err');
  btn.disabled = true;
  const r = await act(() => post(`/contacts/${CD.contact.id}/email`, { subject, body }), 'Email sent');
  btn.disabled = false;
  if (r) { CD._tab = 'conversation'; cdReload(); }
}
function showCdTab(k) { if (CD) CD._tab = k; $$('#cd-modal .tab').forEach((t) => t.classList.toggle('active', t.dataset.tab === k)); $$('#cd-modal .cd-tab').forEach((t) => { t.style.display = t.id === 'cd-tab-' + k ? 'block' : 'none'; }); }
async function cdReload() { await openContact(CD.contact.id); if (location.hash.startsWith('#/contacts')) loadContacts(); }
async function cdSave() {
  const body = { ...readContactFields('cd'), dnd: $('#cd-dnd').checked ? 1 : 0, email_dnd: $('#cd-ednd').checked ? 1 : 0 };
  if (await act(() => patch(`/contacts/${CD.contact.id}`, body), 'Contact saved')) cdReload();
}
async function cdAddTag() { const v = $('#cd-newtag').value.trim(); if (!v) return; if (await act(() => post(`/contacts/${CD.contact.id}/tags`, { tags: v }))) { await refreshTags(); cdReload(); } }
async function cdRemoveTag(t) { if (await act(() => del(`/contacts/${CD.contact.id}/tags/${encodeURIComponent(t)}`))) cdReload(); }
async function cdSendSms(btn) {
  const el = $('#cd-sms'); const body = el.value.trim(); if (!body) return;
  btn.disabled = true;
  const r = await act(() => post(`/contacts/${CD.contact.id}/sms`, { body }), 'Sent');
  btn.disabled = false;
  if (r) { CD._tab = 'conversation'; cdReload(); }
}
async function cdAddNote() { const b = $('#cd-note').value.trim(); if (!b) return; if (await act(() => post(`/contacts/${CD.contact.id}/notes`, { body: b }))) { CD._tab = 'notes'; cdReload(); } }
async function cdDeleteNote(id) { if (confirm('Delete this note?') && await act(() => del(`/notes/${id}`))) cdReload(); }
async function cdAddTask() { const t = $('#cd-task').value.trim(); if (!t) return; if (await act(() => post(`/contacts/${CD.contact.id}/tasks`, { title: t, due_at: $('#cd-task-due').value }))) { CD._tab = 'tasks'; cdReload(); } }
async function cdTaskDone(id, done) { if (await act(() => post(`/tasks/${id}/done`, { done: done ? 1 : 0 }))) cdReload(); }
async function cdDeleteTask(id) { if (confirm('Delete this task?') && await act(() => del(`/tasks/${id}`))) cdReload(); }
async function cdDelete() {
  if (!confirm(`Delete ${displayName(CD.contact)} and all their messages, notes and tasks? This can't be undone.`)) return;
  if (await act(() => del(`/contacts/${CD.contact.id}`), 'Contact deleted')) { closeModal($('#cd-modal')); CD = null; if (location.hash.startsWith('#/contacts')) { if (location.hash !== '#/contacts') location.hash = '#/contacts'; else loadContacts(); } }
}

// ----- CSV import wizard -----
let IMP = null;
function openImport() {
  IMP = null;
  const m = openModal(`${modalHead('Import contacts from CSV')}<div id="imp-body">
  <div class="dropzone" id="imp-drop"><div style="margin-bottom:8px">${ic('upload','lg')}</div><b>Drop a CSV file here or click to choose</b><div class="small" style="margin-top:6px">Excel / Google Sheets: File → Download / Save As → CSV. Each row needs a phone number or email. Max 50 MB.</div></div>
  <input type="file" id="imp-file" accept=".csv,.txt,.tsv,text/csv" hidden>
  <div class="hint" style="margin-top:12px">Next you'll match your columns to contact fields (first name, phone, address, custom fields…). Existing contacts are matched by phone, then email.</div></div>`, 'wide');
  const drop = $('#imp-drop', m), file = $('#imp-file', m);
  drop.onclick = () => file.click();
  drop.ondragover = (e) => { e.preventDefault(); drop.classList.add('drag'); };
  drop.ondragleave = () => drop.classList.remove('drag');
  drop.ondrop = (e) => { e.preventDefault(); drop.classList.remove('drag'); if (e.dataTransfer.files[0]) uploadImport(e.dataTransfer.files[0]); };
  file.onchange = () => { if (file.files[0]) uploadImport(file.files[0]); };
}
async function uploadImport(f) {
  $('#imp-body').innerHTML = `<div class="empty">Reading ${esc(f.name)}…</div>`;
  const fd = new FormData(); fd.append('file', f);
  const d = await act(() => api('/contacts/import/preview', { method: 'POST', body: fd }));
  if (!d) { openImport(); return; }
  IMP = d;
  renderImportMapping();
}
function mapOptions(h, cur) {
  const std = S.fields.filter((f) => f.group === 'Contact' && !['tags', 'dnd', 'email_dnd'].includes(f.key));
  const o = (v, l) => `<option value="${esc(v)}" ${v === cur ? 'selected' : ''}>${esc(l)}</option>`;
  return o('', '— Don\'t import —') +
    `<optgroup label="Contact fields">${std.map((f) => o(f.key, f.label)).join('')}${o('tags', 'Tags (comma separated)')}${o('notes', 'Add as a Note')}${o('dnd', 'DND (yes/no)')}</optgroup>` +
    (S.cfDefs.length ? `<optgroup label="Custom fields">${S.cfDefs.map((d) => o('cf:' + d.field_key, d.label)).join('')}</optgroup>` : '') +
    `<optgroup label="New">${o('new:' + h + '|text', `+ Create custom field "${h}"`)}${o('new:' + h + '|number', `+ Create number field "${h}"`)}${o('new:' + h + '|date', `+ Create date field "${h}"`)}</optgroup>`;
}
function renderImportMapping() {
  const d = IMP;
  $('#imp-body').innerHTML = `<div class="row" style="margin-bottom:10px"><b>${esc(d.filename)}</b><span class="muted">${d.total_rows.toLocaleString()} rows · ${d.headers.length} columns</span></div>
  <div class="table-wrap" style="max-height:46vh"><table class="map-table"><thead><tr><th>Column in your file</th><th>Sample values</th><th style="width:300px">Import into</th></tr></thead><tbody>
  ${d.headers.map((h, i) => `<tr><td><b>${esc(h)}</b></td><td class="muted small trunc" style="max-width:320px">${(d.samples[h] || []).map(esc).join(' · ') || '<i>empty</i>'}</td><td><select class="imp-map" data-i="${i}">${mapOptions(h, d.suggested_mapping[h] || '')}</select></td></tr>`).join('')}
  </tbody></table></div>
  <div class="grid2" style="margin-top:14px">
    <div class="fg"><label>Add these tags to every imported contact</label><input id="imp-tags" list="tag-dl4" placeholder="e.g. Dallas list, Nov 2026"><datalist id="tag-dl4">${S.tags.map((t) => `<option value="${esc(t.name)}">`).join('')}</datalist></div>
    <div class="fg"><label>If a contact already exists (same phone or email)</label><select id="imp-mode"><option value="update">Update it — fill in new info, keep existing data</option><option value="skip">Skip that row</option><option value="create">Create a duplicate anyway</option></select></div>
  </div>
  <div class="fg"><label>Source label</label><input id="imp-source" value="csv: ${esc(d.filename)}"></div>
  <label class="check"><input type="checkbox" id="imp-trigger"> Run workflows for imported contacts ("Contact Created" / "Tag Added" triggers)</label>
  <div class="hint">Leave this off unless you want automations (like welcome texts) to fire for every imported contact.</div>
  <div class="modal-foot"><button class="btn-sec" onclick="openImportAgain()">Choose another file</button><button id="imp-go">Import ${d.total_rows.toLocaleString()} contacts</button></div>`;
  $('#imp-go').onclick = startImport;
}
function openImportAgain() { closeModal($('#imp-body')); openImport(); }
async function startImport() {
  const mapping = {};
  $$('.imp-map').forEach((s) => { if (s.value) mapping[IMP.headers[+s.dataset.i]] = s.value; });
  const vals = Object.values(mapping);
  if (!vals.includes('phone') && !vals.includes('email')) { toast('Map at least one column to Phone or Email', 'err'); return; }
  const dup = vals.filter((v, i) => !['tags', 'notes'].includes(v) && !v.startsWith('new:') && vals.indexOf(v) !== i);
  if (dup.length) { toast('A field is mapped twice: ' + [...new Set(dup)].map((k) => fieldLabel(k.startsWith('cf:') ? 'cf.' + k.slice(3) : k)).join(', '), 'err'); return; }
  const body = { mapping, tags: $('#imp-tags').value, duplicate_mode: $('#imp-mode').value, trigger_workflows: $('#imp-trigger').checked, source: $('#imp-source').value };
  const r = await act(() => post(`/contacts/import/${IMP.import_id}/start`, body)); if (!r) return;
  $('#imp-body').innerHTML = `<div style="padding:20px 0"><div class="row" style="margin-bottom:8px"><b>Importing…</b><span class="grow"></span><span id="imp-prog-txt" class="muted">0 / ${IMP.total_rows.toLocaleString()}</span></div><div class="progress"><div id="imp-bar" style="width:0%"></div></div></div>`;
  const poll = async () => {
    const st = await act(() => api(`/contacts/import/${IMP.import_id}`)); if (!st) return;
    const pct = st.total_rows ? Math.round((st.processed / st.total_rows) * 100) : 100;
    const bar = $('#imp-bar'); if (!bar) return;
    bar.style.width = pct + '%'; $('#imp-prog-txt').textContent = `${st.processed.toLocaleString()} / ${st.total_rows.toLocaleString()}`;
    if (st.status === 'running') { setTimeout(poll, 800); return; }
    await Promise.all([refreshTags(), refreshFields(), refreshLists()]);
    const errs = st.errors || [];
    $('#imp-body').innerHTML = `<div class="stats" style="margin-top:6px"><div class="stat"><div class="stat-num" style="color:var(--ok)">${st.created.toLocaleString()}</div><div class="stat-label">New contacts</div></div><div class="stat"><div class="stat-num">${st.updated.toLocaleString()}</div><div class="stat-label">Existing contacts updated</div></div><div class="stat"><div class="stat-num" style="color:var(--warn)">${st.skipped.toLocaleString()}</div><div class="stat-label">Rows skipped</div></div></div>
    ${st.status === 'failed' ? '<div class="card" style="border-color:var(--danger)"><b>The import stopped with an error.</b> Nothing from the failed batch was saved.</div>' : ''}
    ${errs.length ? `<div class="section-title">Row notes (${errs.length}${errs.length >= 500 ? '+' : ''})</div><div class="table-wrap" style="max-height:30vh"><table><thead><tr><th>Row</th><th>Note</th></tr></thead><tbody>${errs.slice(0, 500).map((e) => `<tr><td>${e.row}</td><td>${esc(e.error)}</td></tr>`).join('')}</tbody></table></div>` : ''}
    <div class="modal-foot"><button onclick="closeModal(this);if(location.hash.startsWith('#/contacts'))loadContacts()">Done</button></div>`;
  };
  setTimeout(poll, 500);
}

// =====================================================================
// CONVERSATIONS
// =====================================================================
const CV = { id: null, q: '', unread: false, ch: 'sms', chFor: null };
async function pageConversations(args) {
  if (args[0]) CV.id = Number(args[0]);
  $('#page').innerHTML = `<div class="conv-layout"><div class="card conv-list" style="margin:0;padding:0;display:flex;flex-direction:column">
    <div style="padding:10px;border-bottom:1px solid var(--border)"><input type="search" id="cv-q" placeholder="Search conversations…" value="${esc(CV.q)}"><label class="check small" style="margin-top:8px"><input type="checkbox" id="cv-unread" ${CV.unread ? 'checked' : ''}> Unread only</label></div>
    <div id="cv-list" style="overflow:auto;flex:1"></div></div>
    <div class="card conv-pane" style="margin:0" id="cv-pane"><div class="empty">Select a conversation</div></div></div>`;
  $('#cv-q').addEventListener('input', debounce((e) => { CV.q = e.target.value; loadConvList(); }, 300));
  $('#cv-unread').addEventListener('change', (e) => { CV.unread = e.target.checked; loadConvList(); });
  await loadConvList();
  if (CV.id) openConv(CV.id);
  S.timers.push(setInterval(() => { loadConvList(); if (CV.id) openConv(CV.id, true); }, 10000));
}
async function loadConvList() {
  const d = await act(() => api('/conversations?' + qs({ q: CV.q, filter: CV.unread ? 'unread' : '' }))); if (!d) return;
  const el = $('#cv-list'); if (!el) return;
  el.innerHTML = d.conversations.map((c) => `<div class="conv-item ${c.id === CV.id ? 'active' : ''}" onclick="openConv(${c.id})"><div class="nm"><span>${esc(displayName(c))}</span><span class="muted small" style="font-weight:400">${c.unread ? '<span class="dot"></span> ' : ''}${fmtDate(c.last_at, false)}</span></div><div class="lm">${c.last_direction === 'outbound' ? 'You: ' : ''}${esc(c.last_message)}</div></div>`).join('') || '<div class="empty">No conversations</div>';
  refreshUnread();
}
async function openConv(id, silent) {
  CV.id = id;
  const d = silent ? await api(`/conversations/${id}`).catch(() => null) : await act(() => api(`/conversations/${id}`)); if (!d) return;
  const pane = $('#cv-pane'); if (!pane) return;
  const draft = $('#cv-msg')?.value || '';
  const c = d.conversation;
  const thread = $('#cv-thread');
  const atBottom = !thread || thread.scrollTop + thread.clientHeight >= thread.scrollHeight - 30;
  if (silent && thread) { thread.innerHTML = d.messages.map(msgHtml).join(''); if (atBottom) thread.scrollTop = thread.scrollHeight; return; }
  pane.innerHTML = `<div class="card-head" style="border-bottom:1px solid var(--border);padding-bottom:10px"><div><h3><span class="link" onclick="openContact(${c.contact_id})">${esc(displayName(c))}</span> ${c.dnd ? '<span class="pill st-failed">DND</span>' : ''}</h3><div class="muted small">${esc(fmtPhone(c.phone))}${c.email ? ' · ' + esc(c.email) : ''}</div></div><button class="btn-sec btn-sm" onclick="openContact(${c.contact_id})">View contact</button></div>
    <div class="thread" id="cv-thread">${d.messages.map(msgHtml).join('') || '<div class="empty">No messages</div>'}</div>
    <div style="border-top:1px solid var(--border);padding-top:10px">${(() => {
      const lastIn = [...d.messages].reverse().find((m) => m.direction === 'inbound');
      const lastEmail = [...d.messages].reverse().find((m) => m.channel === 'email');
      if (CV.chFor !== id) { CV.ch = lastIn && lastIn.channel === 'email' && c.email ? 'email' : 'sms'; CV.chFor = id; }
      const subj = lastEmail ? (/^re:/i.test(lastEmail.subject || '') ? lastEmail.subject : 'Re: ' + (lastEmail.subject || '')) : '';
      return `<div class="row" style="gap:6px;margin-bottom:6px"><div class="seg"><button class="${CV.ch === 'sms' ? 'on' : ''}" onclick="CV.ch='sms';openConv(${id})">${ic('sms')}SMS</button><button class="${CV.ch === 'email' ? 'on' : ''}" ${c.email ? '' : 'disabled title="This contact has no email address"'} onclick="CV.ch='email';openConv(${id})">${ic('mail')}Email</button></div>${CV.ch === 'email' ? `<input id="cv-subj" class="grow" value="${esc(subj)}" placeholder="Subject">` : ''}</div>`;
    })()}${composer('cv-msg', draft, { rows: CV.ch === 'email' ? 4 : 2, contactId: c.contact_id, sms: CV.ch !== 'email', placeholder: CV.ch === 'email' ? (c.email_dnd ? 'Contact unsubscribed from email' : 'Write an email reply… (sent from your connected email)') : (c.dnd ? 'Contact is DND — messages are blocked' : 'Type a reply…') })}<div class="row" style="justify-content:flex-end;margin-top:6px"><button id="cv-send" onclick="sendConv(this)" ${(CV.ch === 'email' ? c.dnd || c.email_dnd : c.dnd) ? 'disabled' : ''}>Send ${CV.ch === 'email' ? 'email' : 'text'}</button></div></div>`;
  $('#cv-msg').addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) sendConv($('#cv-send')); });
  const th = $('#cv-thread'); th.scrollTop = th.scrollHeight;
  $$('.conv-item').forEach((el) => el.classList.toggle('active', el.getAttribute('onclick') === `openConv(${id})`));
  if (location.hash !== `#/conversations/${id}`) history.replaceState(null, '', `#/conversations/${id}`);
}
async function sendConv(btn) {
  const body = $('#cv-msg').value.trim(); if (!body) return;
  btn.disabled = true;
  const r = await act(() => post(`/conversations/${CV.id}/reply`, CV.ch === 'email' ? { body, channel: 'email', subject: ($('#cv-subj')?.value || '').trim() } : { body }), CV.ch === 'email' ? 'Email sent' : undefined);
  btn.disabled = false;
  if (r) { $('#cv-msg').value = ''; openConv(CV.id); loadConvList(); }
}

// =====================================================================
// CAMPAIGNS
// =====================================================================
async function pageCampaigns() {
  $('#topbar-right').innerHTML = `<button onclick="openCampaignModal()">${ic('plus')}New Campaign</button>`;
  $('#page').innerHTML = `<div class="card"><div class="table-wrap"><table><thead><tr><th>Campaign</th><th>Status</th><th>Recipients</th><th>Sent</th><th>Failed / skipped</th><th>Replies / opens</th><th>When</th><th></th></tr></thead><tbody id="camp-body"><tr><td class="empty" colspan="8">Loading…</td></tr></tbody></table></div></div>`;
  await loadCampaigns();
  S.timers.push(setInterval(() => { if ($('#camp-body') && !$('.modal-bg')) loadCampaigns(); }, 8000));
}
async function loadCampaigns() {
  const d = await act(() => api('/campaigns')); if (!d) return;
  const el = $('#camp-body'); if (!el) return;
  el.innerHTML = d.campaigns.map((c) => {
    const when = c.status === 'scheduled' ? 'Scheduled ' + fmtDate(c.scheduled_at) : (c.completed_at ? 'Finished ' + fmtDate(c.completed_at) : (c.started_at ? 'Started ' + fmtDate(c.started_at) : 'Created ' + fmtDate(c.created_at)));
    const drip = c.drip_size && c.drip_interval ? `<div class="muted small">Drip: ${c.drip_size} every ${c.drip_interval} min${c.status === 'sending' && c.next_batch_at ? ' · next ' + fmtDate(c.next_batch_at) : ''}</div>` : '';
    const acts = [];
    if (['draft', 'scheduled', 'paused'].includes(c.status)) acts.push(`<button class="btn-ok btn-sm" onclick="campSend('${esc(c.id)}',${c.pending})">${c.status === 'paused' ? 'Resume' : 'Send now'}</button>`);
    if (['draft', 'paused'].includes(c.status)) acts.push(`<button class="btn-sec btn-sm" onclick="campSchedule('${esc(c.id)}')">Schedule</button>`);
    if (['sending', 'scheduled'].includes(c.status)) acts.push(`<button class="btn-sec btn-sm" onclick="campPause('${esc(c.id)}')">Pause</button>`);
    acts.push(`<button class="btn-sec btn-sm" onclick="campStats('${esc(c.id)}')">Stats</button>`);
    if (c.status !== 'sending') acts.push(`<button class="icon-btn" title="Delete" onclick="campDelete('${esc(c.id)}')">${ic('trash')}</button>`);
    const isEmail = c.channel === 'email';
    return `<tr><td><b>${isEmail ? '✉ ' : '💬 '}${esc(c.name)}</b><div class="muted small trunc" style="max-width:280px">${isEmail ? esc(c.subject) : esc(c.message)}</div>${drip}</td><td>${pill(c.status)}</td><td>${c.total.toLocaleString()}</td><td>${c.sent.toLocaleString()}${c.status === 'sending' ? ` <span class="muted small">(${c.pending.toLocaleString()} left)</span>` : ''}</td><td>${c.failed} / ${c.skipped}</td><td>${isEmail ? `${c.opened} opened <span class="muted small">(${c.open_rate}%)</span>` : `${c.replied} <span class="muted small">(${c.reply_rate}%)</span>`}${c.clicked ? `<div class="small muted">🔗 ${c.clicked} clicked (${c.click_rate}%)</div>` : ''}</td><td class="small">${when}</td><td><div class="row" style="gap:4px;flex-wrap:nowrap">${acts.join('')}</div></td></tr>`;
  }).join('') || '<tr><td colspan="8" class="empty">No campaigns yet. Create one, or select contacts on the Contacts page and click "Send SMS".</td></tr>';
}
async function campSend(id, pending) { if (confirm(`Start sending to ${pending.toLocaleString()} recipients now? DND / unsubscribed contacts are skipped automatically.`) && await act(() => post(`/campaigns/${id}/send`), 'Campaign sending')) loadCampaigns(); }
async function campPause(id) { if (await act(() => post(`/campaigns/${id}/pause`), 'Campaign paused')) loadCampaigns(); }
async function campDelete(id) { if (confirm('Delete this campaign and its stats? (Messages already sent stay in conversations.)') && await act(() => del(`/campaigns/${id}`), 'Deleted')) loadCampaigns(); }
function campSchedule(id) {
  openModal(`${modalHead('Schedule campaign')}<div class="fg"><label>Send at (your local time)</label><input type="datetime-local" id="cs-at"></div><div class="modal-foot"><button class="btn-sec" onclick="closeModal(this)">Cancel</button><button id="cs-go">Schedule</button></div>`);
  $('#cs-go').onclick = async (e) => { const v = $('#cs-at').value; if (!v) return toast('Pick a date and time', 'err'); if (await act(() => post(`/campaigns/${id}/schedule`, { scheduled_at: new Date(v).toISOString() }), 'Scheduled')) { closeModal(e.target); loadCampaigns(); } };
}
async function campStats(id) {
  const d = await act(() => api(`/campaigns/${id}/analytics`)); if (!d) return;
  openModal(`${modalHead(esc(d.name))}<div class="stats"><div class="stat"><div class="stat-num">${d.total}</div><div class="stat-label">Recipients</div></div><div class="stat"><div class="stat-num" style="color:var(--ok)">${d.sent}</div><div class="stat-label">Sent</div></div><div class="stat"><div class="stat-num">${d.pending}</div><div class="stat-label">Pending</div></div><div class="stat"><div class="stat-num" style="color:var(--danger)">${d.failed}</div><div class="stat-label">Failed</div></div><div class="stat"><div class="stat-num" style="color:var(--warn)">${d.skipped}</div><div class="stat-label">Skipped (DND / no phone)</div></div><div class="stat"><div class="stat-num">${d.replied}</div><div class="stat-label">Replied (${d.reply_rate}%)</div></div>${d.channel === 'email' ? `<div class="stat"><div class="stat-num">${d.opened}</div><div class="stat-label">Opened (${d.open_rate}%)</div></div>` : ''}<div class="stat"><div class="stat-num">${d.clicked || 0}</div><div class="stat-label">Clicked a link (${d.click_rate || 0}%)</div></div></div>
  <div class="section-title">Message</div><div class="note">${d.channel === 'email' ? `<b>${esc(d.subject)}</b>\n\n` : ''}${esc(d.message)}</div>
  ${d.failures.length ? `<div class="section-title">Failed / skipped</div><div class="table-wrap" style="max-height:35vh"><table><thead><tr><th>Contact</th><th>Status</th><th>Reason</th></tr></thead><tbody>${d.failures.map((f) => `<tr><td><span class="link" onclick="openContact(${f.contact_id})">${esc(f.name || fmtPhone(f.phone))}</span></td><td>${pill(f.status)}</td><td class="small">${esc(f.error)}</td></tr>`).join('')}</tbody></table></div>` : ''}`, 'wide');
}
async function openCampaignModal(opts = {}) {
  const sel = opts.audience?.type === 'selection' ? opts.audience : null;
  const chLabel = opts.channel === 'email' ? 'email' : 'SMS';
  openModal(`${modalHead(sel ? `Send ${chLabel} to ${sel.count.toLocaleString()} selected contacts` : 'New campaign')}
  <div class="grid2"><div class="fg"><label>Campaign name</label><input id="cm-name" placeholder="November promo"></div><div class="fg"><label>Channel</label><select id="cm-ch" onchange="$('#cm-subj-wrap').style.display=this.value==='email'?'':'none';$('#cm-hint').textContent=this.value==='email'?'An unsubscribe link and your business address are added to every email automatically. Unsubscribed and DND contacts are skipped.':'Use variables like {{contact.first_name|there}} — the text after | is used when the field is empty. Include opt-out wording (e.g. Reply STOP to opt out) on cold outreach.'"><option value="sms">SMS</option><option value="email">Email</option></select></div></div>
  <div class="fg" id="cm-subj-wrap" style="display:none"><label>Email subject</label><div class="row"><input id="cm-subj" class="grow" placeholder="Quick question, {{contact.first_name|there}}"><button class="btn-sec btn-sm" data-pop onclick="openVarPicker(this,'cm-subj')">{ }</button></div></div>
  <div class="fg"><label>Message</label>${composer('cm-msg', '', { rows: 5 })}<div class="hint" id="cm-hint">Use variables like {{contact.first_name|there}} — the text after | is used when the field is empty. Include opt-out wording (e.g. Reply STOP to opt out) on cold outreach.</div></div>
  ${sel ? '' : `<div class="fg"><label>Recipients</label><select id="cm-aud" onchange="campAudChange()"><option value="all">All contacts</option><option value="tag">Contacts with a tag</option><option value="smart_list">A smart list</option></select></div>
  <div class="fg" id="cm-aud-tag" style="display:none"><label>Tag</label><select id="cm-tag">${S.tags.map((t) => `<option>${esc(t.name)}</option>`).join('')}</select></div>
  <div class="fg" id="cm-aud-sl" style="display:none"><label>Smart list</label><select id="cm-sl">${S.smartLists.map((l) => `<option value="${esc(l.id)}">${esc(l.name)} (${l.contact_count})</option>`).join('')}</select></div>`}
  <div class="grid2"><div class="fg"><label>Drip: messages per batch (optional)</label><input type="number" min="0" id="cm-ds" placeholder="e.g. 50"></div><div class="fg"><label>Minutes between batches</label><input type="number" min="0" id="cm-di" placeholder="e.g. 15"></div></div>
  <div class="hint">Drip spreads sending out to protect your number's reputation. Leave both blank to send as fast as your provider allows. DND/opted-out contacts are always skipped.</div>
  <div class="fg" style="margin-top:12px"><label>When</label><div class="row"><label class="check"><input type="radio" name="cm-when" value="draft" checked> Save as draft</label><label class="check"><input type="radio" name="cm-when" value="now"> Send now</label><label class="check"><input type="radio" name="cm-when" value="later"> Schedule</label><input type="datetime-local" id="cm-at" style="width:auto"></div></div>
  <div class="modal-foot"><button class="btn-sec" onclick="closeModal(this)">Cancel</button><button id="cm-go">Create campaign</button></div>`, 'wide');
  if (opts.channel === 'email') { const s = $('#cm-ch'); s.value = 'email'; s.dispatchEvent(new Event('change')); }
  if (sel) { const nowR = $('input[name=cm-when][value=now]'); if (nowR) nowR.checked = true; }
  if (sel) $('#cm-name').value = `${chLabel === 'email' ? 'Email' : 'SMS'} to ${sel.count.toLocaleString()} contacts — ${new Date().toLocaleDateString([], { month: 'short', day: 'numeric' })}`;
  $('#cm-go').onclick = async (e) => {
    const body = { name: $('#cm-name').value.trim(), message: $('#cm-msg').value.trim(), drip_size: +$('#cm-ds').value || 0, drip_interval: +$('#cm-di').value || 0, channel: $('#cm-ch').value, subject: $('#cm-subj').value.trim() };
    if (!body.name || !body.message) return toast('Enter a name and message', 'err');
    if (body.channel === 'email' && !body.subject) return toast('Enter an email subject', 'err');
    if (sel) Object.assign(body, sel.payload);
    else {
      const t = $('#cm-aud').value;
      body.audience = t === 'tag' ? { type: 'tag', tag: $('#cm-tag').value } : t === 'smart_list' ? { type: 'smart_list', smart_list_id: $('#cm-sl').value } : { type: 'all' };
    }
    const when = $$('input[name=cm-when]').find((r) => r.checked).value;
    if (when === 'later' && !$('#cm-at').value) return toast('Pick a send time', 'err');
    const r = await act(() => post('/campaigns', body)); if (!r) return;
    if (when === 'now') { if (!confirm(`Send to ${r.recipients.toLocaleString()} recipients now?`)) { toast('Saved as draft'); } else await act(() => post(`/campaigns/${r.id}/send`), 'Campaign sending'); }
    else if (when === 'later') await act(() => post(`/campaigns/${r.id}/schedule`, { scheduled_at: new Date($('#cm-at').value).toISOString() }), 'Campaign scheduled');
    else toast(`Draft saved with ${r.recipients.toLocaleString()} recipients`);
    closeModal(e.target);
    const target = sel ? '#/contacts/bulk' : '#/campaigns';
    if (sel) clearSelection();
    if (location.hash === target) route(); else location.hash = target;
  };
}
function campAudChange() { const v = $('#cm-aud').value; $('#cm-aud-tag').style.display = v === 'tag' ? '' : 'none'; $('#cm-aud-sl').style.display = v === 'smart_list' ? '' : 'none'; }

// =====================================================================
// WORKFLOWS
// =====================================================================
const ACTIONS = {
  send_sms: 'Send SMS', send_email: 'Send email', internal_notify: 'Notify me (email)', wait: 'Wait', add_tag: 'Add tag', remove_tag: 'Remove tag',
  update_field: 'Update contact field', condition: 'If / Else (continue only if…)', opportunity: 'Create / update opportunity', set_dnd: 'Set DND', add_note: 'Add note', create_task: 'Create task', send_review_request: 'Send review request', ai_reply: 'AI reply', webhook: 'Webhook',
};
function pipelineSelect(cur, on) { return `<select onchange="${on}"><option value="">Any pipeline</option>${S.pipelines.map((p) => `<option value="${p.id}" ${String(p.id) === String(cur) ? 'selected' : ''}>${esc(p.name)}</option>`).join('')}</select>`; }
function stageSelect(pid, cur, on, anyLabel = 'Any stage') { const p = S.pipelines.find((x) => String(x.id) === String(pid)); return `<select onchange="${on}"><option value="">${anyLabel}</option>${(p ? p.stages : []).map((s) => `<option value="${s.id}" ${String(s.id) === String(cur) ? 'selected' : ''}>${esc(s.name)}</option>`).join('')}</select>`; }
let WF = null;
async function pageWorkflows() {
  $('#topbar-right').innerHTML = `<button onclick="openWorkflow()">${ic('plus')}New Workflow</button>`;
  const [d, t] = await Promise.all([api('/workflows'), api('/workflow-templates')]);
  S.triggers = d.triggers; S.wfTemplates = t.templates;
  $('#page').innerHTML = `<div class="card"><div class="row" style="margin-bottom:12px"><span class="muted small">Start from a template:</span>${t.templates.map((x, i) => `<button class="btn-sec btn-sm" onclick="openWorkflow(null,${i})">${esc(x.name)}</button>`).join('')}</div>
  <div class="table-wrap"><table><thead><tr><th>Workflow</th><th>Trigger</th><th>Status</th><th>Active / total enrolled</th><th></th></tr></thead><tbody>
  ${d.workflows.map((w) => { const tc = JSON.parse(w.trigger_config || '{}'); const steps = JSON.parse(w.steps || '[]'); return `<tr><td><span class="link" onclick="openWorkflow('${esc(w.id)}')">${esc(w.name)}</span><div class="muted small">${steps.length} step${steps.length === 1 ? '' : 's'}</div></td><td>${esc(d.triggers[w.trigger_type] || w.trigger_type)}${tc.tag ? `: <b>${esc(tc.tag)}</b>` : ''}${tc.keyword ? `: contains "<b>${esc(tc.keyword)}</b>"` : ''}${tc.reply_class && REPLY_CLASSES[tc.reply_class] ? `: <b>${REPLY_CLASSES[tc.reply_class][0]}</b>` : ''}</td><td>${pill(w.status)}</td><td>${w.active_count} / ${w.enrollment_count}</td>
  <td><div class="row" style="gap:4px;flex-wrap:nowrap"><button class="btn-sec btn-sm" onclick="openWorkflow('${esc(w.id)}')">Edit</button><button class="btn-sm ${w.status === 'published' ? 'btn-sec' : 'btn-ok'}" onclick="wfToggle('${esc(w.id)}','${w.status === 'published' ? 'draft' : 'published'}')">${w.status === 'published' ? 'Unpublish' : 'Publish'}</button><button class="btn-sec btn-sm" onclick="wfLogs('${esc(w.id)}')">History</button><button class="icon-btn" onclick="wfDelete('${esc(w.id)}')">${ic('trash')}</button></div></td></tr>`; }).join('') || '<tr><td colspan="5" class="empty">No workflows yet</td></tr>'}
  </tbody></table></div></div>`;
}
async function wfToggle(id, status) { if (await act(() => patch(`/workflows/${id}`, { status }), status === 'published' ? 'Published — it will now run on new triggers' : 'Unpublished — active contacts are paused')) pageWorkflows(); }
async function wfDelete(id) { if (confirm('Delete this workflow and its history? Contacts in it will stop receiving its steps.') && await act(() => del(`/workflows/${id}`), 'Deleted')) pageWorkflows(); }
async function openWorkflow(id, tplIndex) {
  if (!S.triggers) { const d = await api('/workflows'); S.triggers = d.triggers; }
  const [forms, links] = await Promise.all([api('/forms').then((d) => d.forms), api('/trigger-links').then((d) => d.links).catch(() => [])]);
  if (id) { const d = await act(() => api(`/workflows/${id}`)); if (!d) return; WF = { id, ...d.workflow }; }
  else if (tplIndex !== undefined) { const t = JSON.parse(JSON.stringify(S.wfTemplates[tplIndex])); WF = { id: null, name: t.name, trigger_type: t.trigger_type, trigger_config: t.trigger_config || {}, steps: t.steps, status: 'draft' }; }
  else WF = { id: null, name: '', trigger_type: 'contact_created', trigger_config: {}, steps: [], status: 'draft' };
  WF.forms = forms; WF.links = links;
  const m = openModal(`${modalHead(id ? 'Edit workflow' : 'New workflow')}<div id="wf-body"></div>
    <div class="modal-foot"><button class="btn-sec" onclick="closeModal(this)">Cancel</button><button class="btn-sec" onclick="wfSave('draft')">Save as draft</button><button class="btn-ok" onclick="wfSave('published')">Save &amp; publish</button></div>`, 'wide');
  m.id = 'wf-modal';
  wfRender();
}
function wfRender() {
  const tc = WF.trigger_config || (WF.trigger_config = {});
  const t = WF.trigger_type;
  let cfg = '';
  if (t === 'tag_added' || t === 'tag_removed') cfg = `<div class="fg"><label>Tag</label><input list="wf-tags" value="${esc(tc.tag || '')}" oninput="WF.trigger_config.tag=this.value" placeholder="Any tag (leave blank)"><datalist id="wf-tags">${S.tags.map((x) => `<option value="${esc(x.name)}">`).join('')}</datalist></div>`;
  if (t === 'review_submitted') cfg = `<div class="fg"><label>Which ratings</label><select onchange="WF.trigger_config.sentiment=this.value"><option value="">Any rating</option><option value="positive" ${tc.sentiment === 'positive' ? 'selected' : ''}>Happy (at or above your threshold)</option><option value="negative" ${tc.sentiment === 'negative' ? 'selected' : ''}>Unhappy (left private feedback)</option></select></div>`;
  if (t === 'missed_call') cfg = '<div class="hint">Fires when someone calls your Twilio number and nobody answers. Turn on missed-call text back in Settings → Phone & SMS.</div>';
  if (t === 'trigger_link_clicked') cfg = `<div class="fg"><label>Link</label><select onchange="WF.trigger_config.link_id=this.value"><option value="">Any trigger link</option>${(WF.links || []).map((l) => `<option value="${l.id}" ${String(tc.link_id) === String(l.id) ? 'selected' : ''}>${esc(l.name)}</option>`).join('')}</select><div class="hint">Fires the first time a contact clicks the link. Create links under Marketing → Trigger Links.</div></div>`;
  if (t === 'form_submitted') cfg = `<div class="fg"><label>Form</label><select onchange="WF.trigger_config.form_key=this.value"><option value="">Any form</option>${WF.forms.map((f) => `<option value="${esc(f.form_key)}" ${tc.form_key === f.form_key ? 'selected' : ''}>${esc(f.name)}</option>`).join('')}</select></div>`;
  if (t === 'customer_replied') cfg = `<div class="fg"><label>Only if the reply contains (optional)</label><input value="${esc(tc.keyword || '')}" oninput="WF.trigger_config.keyword=this.value" placeholder="e.g. yes"></div>
    <div class="fg"><label>Channel</label><select onchange="WF.trigger_config.channel=this.value"><option value="">SMS or email</option><option value="sms" ${tc.channel === 'sms' ? 'selected' : ''}>SMS only</option><option value="email" ${tc.channel === 'email' ? 'selected' : ''}>Email only</option><option value="webchat" ${tc.channel === 'webchat' ? 'selected' : ''}>Web chat only</option></select></div>
    <div class="fg"><label>Only if the reply type is (Sendivo AI classification)</label><select onchange="WF.trigger_config.reply_class=this.value"><option value="">Any reply</option>${Object.entries(REPLY_CLASSES).map(([k, v]) => `<option value="${k}" ${tc.reply_class === k ? 'selected' : ''}>${v[0]}</option>`).join('')}</select><div class="hint">Sendivo labels each reply automatically — e.g. start a workflow only when a lead replies Positive.</div></div>`;
  if (t === 'manual') cfg = `<div class="hint">Contacts enter this workflow only when you add them from the Contacts page (select → "Add to workflow").</div>`;
  if (['opportunity_created', 'opportunity_stage_changed', 'opportunity_status_changed'].includes(t)) {
    cfg = `<div class="grid2"><div class="fg"><label>Pipeline</label>${pipelineSelect(tc.pipeline_id, "WF.trigger_config.pipeline_id=this.value;WF.trigger_config.stage_id='';wfRender()")}</div>`;
    if (t === 'opportunity_stage_changed') cfg += `<div class="fg"><label>Moved into stage</label>${stageSelect(tc.pipeline_id, tc.stage_id, 'WF.trigger_config.stage_id=this.value', tc.pipeline_id ? 'Any stage' : 'Pick a pipeline first')}</div>`;
    if (t === 'opportunity_status_changed') cfg += `<div class="fg"><label>New status</label><select onchange="WF.trigger_config.status=this.value"><option value="">Any status</option>${['open', 'won', 'lost', 'abandoned'].map((s) => `<option ${tc.status === s ? 'selected' : ''}>${s}</option>`).join('')}</select></div>`;
    cfg += '</div>';
  }
  if (['appointment_booked', 'appointment_status_changed'].includes(t)) {
    cfg = `<div class="grid2"><div class="fg"><label>Calendar</label><select onchange="WF.trigger_config.calendar_id=this.value"><option value="">Any calendar</option>${S.calendars.map((c) => `<option value="${c.id}" ${String(c.id) === String(tc.calendar_id) ? 'selected' : ''}>${esc(c.name)}</option>`).join('')}</select></div>`;
    if (t === 'appointment_status_changed') cfg += `<div class="fg"><label>New status</label><select onchange="WF.trigger_config.status=this.value"><option value="">Any</option>${['confirmed', 'cancelled', 'showed', 'noshow'].map((s) => `<option ${tc.status === s ? 'selected' : ''}>${s}</option>`).join('')}</select></div>`;
    cfg += '</div>';
  }
  $('#wf-body').innerHTML = `<div class="fg"><label>Workflow name</label><input value="${esc(WF.name)}" oninput="WF.name=this.value" placeholder="New lead follow-up"></div>
  <div class="trigger-box"><div class="step-head"><span class="step-num">⚡</span><span class="step-type">Trigger</span></div>
    <div class="fg"><select onchange="WF.trigger_type=this.value;WF.trigger_config={stop_on_reply:WF.trigger_config.stop_on_reply,allow_reentry:WF.trigger_config.allow_reentry};wfRender()">${Object.entries(S.triggers).map(([k, l]) => `<option value="${k}" ${k === t ? 'selected' : ''}>${esc(l)}</option>`).join('')}</select></div>${cfg}
    <div class="row"><label class="check"><input type="checkbox" ${tc.stop_on_reply ? 'checked' : ''} onchange="WF.trigger_config.stop_on_reply=this.checked"> Stop when the contact replies</label><label class="check"><input type="checkbox" ${tc.allow_reentry ? 'checked' : ''} onchange="WF.trigger_config.allow_reentry=this.checked"> Allow re-entry (contact can go through again)</label></div></div>
  <div id="wf-steps">${WF.steps.map((s, i) => `<div class="step-connector"></div>${stepHtml(s, i)}`).join('')}</div>
  <div class="step-connector"></div>
  <div class="card" style="background:var(--card2);margin:0"><div class="muted small" style="margin-bottom:8px">Add a step</div><div class="add-steps">${Object.entries(ACTIONS).map(([k, l]) => `<button class="btn-sec btn-sm" onclick="wfAdd('${k}')">+ ${esc(l)}</button>`).join('')}</div></div>`;
  ensureCondSetters();
}
function wfAdd(a) {
  const defaults = { opportunity: { pipeline_id: S.pipelines[0]?.id || '' }, wait: { minutes: 60, _unit: 'hours', _amount: 1 }, set_dnd: { dnd: 1 }, condition: { match: 'all', conditions: [{ field: 'tags', operator: 'has_tag', value: '' }] }, create_task: { title: 'Follow up with {{contact.first_name}}', due_in_days: 1 }, internal_notify: { to: '{{user.email}}', subject: '', body: '' } };
  WF.steps.push({ action: a, config: JSON.parse(JSON.stringify(defaults[a] || {})) });
  wfRender();
  const steps = $$('#wf-steps .step'); steps[steps.length - 1]?.scrollIntoView({ behavior: 'smooth', block: 'center' });
}
function wfMove(i, d) { const j = i + d; if (j < 0 || j >= WF.steps.length) return; [WF.steps[i], WF.steps[j]] = [WF.steps[j], WF.steps[i]]; wfRender(); }
function wfRemove(i) { WF.steps.splice(i, 1); wfRender(); }
function wfSet(i, k, v) { WF.steps[i].config[k] = v; }
function waitParts(cfg) {
  const m = Number(cfg.minutes || 0);
  if (cfg._unit) return [cfg._amount ?? '', cfg._unit];
  if (cfg.mode === 'before_appointment' && !m) return [0, 'minutes'];
  if (m && m % 1440 === 0) return [m / 1440, 'days'];
  if (m && m % 60 === 0) return [m / 60, 'hours'];
  return [m, 'minutes'];
}
function wfWait(i) {
  const amt = Number($(`#wf-w-amt-${i}`).value), unit = $(`#wf-w-unit-${i}`).value;
  const cfg = WF.steps[i].config; cfg._amount = amt; cfg._unit = unit;
  cfg.minutes = Math.round(amt * ({ minutes: 1, hours: 60, days: 1440 }[unit]));
}
function stepHtml(s, i) {
  const c = s.config || (s.config = {});
  const on = (k) => `oninput="wfSet(${i},'${k}',this.value)"`;
  let body = '';
  switch (s.action) {
    case 'send_sms': body = composer(`wf-sms-${i}`, c.message || '', { rows: 3, oninput: `wfSet(${i},'message',this.value)` }); break;
    case 'send_email': body = `<div class="fg"><label>Subject</label><div class="row"><input id="wf-es-${i}" class="grow" value="${esc(c.subject || '')}" ${on('subject')}><button class="btn-sec btn-sm" data-pop onclick="openVarPicker(this,'wf-es-${i}')">{ }</button></div></div><label>Body</label>${composer(`wf-eb-${i}`, c.body || '', { rows: 4, oninput: `wfSet(${i},'body',this.value)`, sms: false, noTemplates: true })}<div class="hint">Sent from your server's mail address; replies go to your Business Email (Settings).</div>`; break;
    case 'internal_notify': body = `<div class="fg"><label>Send to</label><input value="${esc(c.to || '')}" ${on('to')} placeholder="{{user.email}} or you@company.com"></div><div class="fg"><label>Subject</label><input value="${esc(c.subject || '')}" ${on('subject')} placeholder="New reply from {{contact.full_name}}"></div><label>Body</label>${composer(`wf-nb-${i}`, c.body || '', { rows: 3, oninput: `wfSet(${i},'body',this.value)`, sms: false, noTemplates: true })}`; break;
    case 'wait': { const [amt, unit] = waitParts(c); const before = c.mode === 'before_appointment'; body = `<div class="row"><select style="width:auto" onchange="WF.steps[${i}].config.mode=this.value==='before'?'before_appointment':'';wfRender()"><option value="delay" ${!before ? 'selected' : ''}>Wait for</option><option value="before" ${before ? 'selected' : ''}>Wait until … before appointment</option></select><input type="number" min="${before ? 0 : 1}" id="wf-w-amt-${i}" value="${esc(amt)}" style="width:100px" oninput="wfWait(${i})"><select id="wf-w-unit-${i}" style="width:auto" onchange="wfWait(${i})">${['minutes', 'hours', 'days'].map((u) => `<option ${u === unit ? 'selected' : ''}>${u}</option>`).join('')}</select><span class="muted small">${before ? "before the contact's next appointment (continues right away if there is none)" : 'then continue'}</span></div>`; break; }
    case 'add_tag': case 'remove_tag': body = `<input list="wf-tags2" value="${esc(c.tag || '')}" ${on('tag')} placeholder="Tag name (comma separate for several)"><datalist id="wf-tags2">${S.tags.map((x) => `<option value="${esc(x.name)}">`).join('')}</datalist>`; break;
    case 'update_field': body = `<div class="grid2"><div><label>Field</label><select onchange="wfSet(${i},'field',this.value)"><option value="">Choose…</option>${fieldOptions(c.field || '', { exclude: NON_EDITABLE })}</select></div><div><label>New value (variables allowed)</label><input id="wf-uv-${i}" value="${esc(c.value || '')}" ${on('value')}></div></div>`; break;
    case 'condition': {
      const conds = c.conditions || (c.conditions = c.field ? [{ field: c.field, operator: ({ equals: 'is', not_equals: 'is_not' })[c.operator] || c.operator, value: c.value }] : []);
      body = `<div class="row" style="margin-bottom:8px"><span class="small muted">Continue only if the contact matches</span><select style="width:auto" onchange="wfSet(${i},'match',this.value)">${['all', 'any'].map((m) => `<option value="${m}" ${(c.match || 'all') === m ? 'selected' : ''}>${m.toUpperCase()}</option>`).join('')}</select><span class="small muted">of:</span></div>` +
        conds.map((cd, j) => { const type = fieldDef(cd.field)?.type || 'text'; return `<div class="filter-row"><select onchange="wfCondField(${i},${j},this.value)">${fieldOptions(cd.field)}</select><select onchange="WF.steps[${i}].config.conditions[${j}].operator=this.value;wfRender()">${opsFor(type).map((o) => `<option value="${o}" ${o === cd.operator ? 'selected' : ''}>${esc(opLabel(o, type))}</option>`).join('')}</select><div>${valueInput(cd, j, `wfc${i}_`)}</div><button class="icon-btn" onclick="WF.steps[${i}].config.conditions.splice(${j},1);wfRender()">✕</button></div>`; }).join('') +
        `<button class="btn-sec btn-sm" onclick="WF.steps[${i}].config.conditions.push({field:'tags',operator:'has_tag',value:''});wfRender()">+ Add rule</button><div class="hint">If the contact doesn't match, they exit the workflow here.</div>`;
      break;
    }
    case 'opportunity': body = `<div class="grid2"><div class="fg"><label>Pipeline *</label>${pipelineSelect(c.pipeline_id, `wfSet(${i},'pipeline_id',this.value);wfSet(${i},'stage_id','');wfRender()`).replace('Any pipeline', 'Choose…')}</div><div class="fg"><label>Stage</label>${stageSelect(c.pipeline_id, c.stage_id, `wfSet(${i},'stage_id',this.value)`, 'First stage / keep current')}</div></div>
      <div class="grid3"><div><label>Name (optional)</label><input value="${esc(c.name || '')}" oninput="wfSet(${i},'name',this.value)" placeholder="{{contact.full_name}}"></div><div><label>Value (optional)</label><input type="number" step="any" value="${esc(c.value || '')}" oninput="wfSet(${i},'value',this.value)"></div><div><label>Status</label><select onchange="wfSet(${i},'status',this.value)"><option value="">Keep / open</option>${['open', 'won', 'lost', 'abandoned'].map((s) => `<option ${c.status === s ? 'selected' : ''}>${s}</option>`).join('')}</select></div></div>
      <div class="hint">Creates an opportunity for the contact in this pipeline, or moves/updates their existing one.</div>`; break;
    case 'set_dnd': body = `<select onchange="wfSet(${i},'dnd',+this.value)"><option value="1" ${c.dnd ? 'selected' : ''}>Turn DND on (stop all messages)</option><option value="0" ${!c.dnd ? 'selected' : ''}>Turn DND off</option></select>`; break;
    case 'add_note': body = composer(`wf-note-${i}`, c.body || '', { rows: 2, oninput: `wfSet(${i},'body',this.value)`, sms: false, noTemplates: true, noPreview: true }); break;
    case 'create_task': body = `<div class="grid2"><div><label>Task</label><input value="${esc(c.title || '')}" ${on('title')}></div><div><label>Due in (days, 0 = no due date)</label><input type="number" min="0" step="any" value="${esc(c.due_in_days ?? 1)}" ${on('due_in_days')}></div></div>`; break;
    case 'send_review_request': body = `<div class="fg"><label>Send by</label><select onchange="WF.steps[${i}].config.channel=this.value"><option value="sms">Text message</option><option value="email" ${s.config.channel === 'email' ? 'selected' : ''}>Email</option></select></div><div class="muted small">Sends your review request message (set it under Marketing → Reputation) with the contact's personal rating link.</div>`; break;
    case 'ai_reply': body = '<div class="muted small">Sends an AI-written reply based on the conversation, using your AI settings (Settings → AI Assistant). Only replies if the last message is from the contact.</div>'; break;
    case 'webhook': body = `<input value="${esc(c.url || '')}" ${on('url')} placeholder="https://hooks.zapier.com/…"><div class="hint">POSTs the contact (all fields, custom fields and tags) as JSON.</div>`; break;
    default: body = '<div class="muted">Unknown step</div>';
  }
  return `<div class="step"><div class="step-head"><span class="step-num">${i + 1}</span><span class="step-type">${esc(ACTIONS[s.action] || s.action)}</span><span class="step-tools"><button class="icon-btn" title="Move up" onclick="wfMove(${i},-1)">↑</button><button class="icon-btn" title="Move down" onclick="wfMove(${i},1)">↓</button><button class="icon-btn" title="Remove" onclick="wfRemove(${i})">✕</button></span></div>${body}</div>`;
}
function wfCondField(i, j, key) { const type = fieldDef(key)?.type || 'text'; WF.steps[i].config.conditions[j] = { field: key, operator: opsFor(type)[0], value: '' }; wfRender(); }
// condition rows rendered by valueInput(prefix=`wfc${i}_`) call window[`wfc${i}_SetVal`](j, value)
function ensureCondSetters() { WF.steps.forEach((s, i) => { window[`wfc${i}_SetVal`] = (j, v) => { WF.steps[i].config.conditions[j].value = v; }; }); }
async function wfSave(status) {
  ensureCondSetters();
  if (!WF.name.trim()) return toast('Name the workflow', 'err');
  const steps = WF.steps.map((s) => { const config = { ...s.config }; delete config._unit; delete config._amount; return { action: s.action, config }; });
  const body = { name: WF.name.trim(), trigger_type: WF.trigger_type, trigger_config: WF.trigger_config, steps, status };
  const r = await act(() => (WF.id ? patch(`/workflows/${WF.id}`, body) : post('/workflows', body)), status === 'published' ? 'Workflow published' : 'Draft saved');
  if (r !== undefined) { closeModal($('#wf-modal')); pageWorkflows(); }
}
async function wfLogs(id) {
  const d = await act(() => api(`/workflows/${id}/logs`)); if (!d) return;
  openModal(`${modalHead('Workflow history')}<div class="tabs"><div class="tab active" data-t="e" onclick="wfLogTab('e')">Contacts (${d.enrollments.length})</div><div class="tab" data-t="l" onclick="wfLogTab('l')">Step log (${d.logs.length})</div></div>
  <div id="wfl-e"><div class="table-wrap" style="max-height:55vh"><table><thead><tr><th>Contact</th><th>Status</th><th>Step</th><th>Enrolled</th><th>Next step at</th><th></th></tr></thead><tbody>${d.enrollments.map((e) => `<tr><td><span class="link" onclick="openContact(${e.contact_id})">${esc(e.contact_name || fmtPhone(e.contact_phone))}</span></td><td>${pill(e.status)}</td><td>${e.current_step + 1}</td><td class="small">${fmtDate(e.enrolled_at)}</td><td class="small">${e.status === 'active' ? fmtDate(e.next_run_at) : ''}</td><td>${e.status === 'active' ? `<button class="btn-sec btn-sm" onclick="wfStopEnr('${esc(id)}',${e.id},this)">Remove</button>` : ''}</td></tr>`).join('') || '<tr><td colspan="6" class="empty">Nobody has entered yet</td></tr>'}</tbody></table></div></div>
  <div id="wfl-l" style="display:none"><div class="table-wrap" style="max-height:55vh"><table><thead><tr><th>Time</th><th>Contact</th><th>Step</th><th>Result</th><th>Detail</th></tr></thead><tbody>${d.logs.map((l) => `<tr><td class="small">${fmtDate(l.executed_at)}</td><td>${esc(l.contact_name || fmtPhone(l.contact_phone))}</td><td class="small">${l.step_index >= 0 ? l.step_index + 1 + '. ' : ''}${esc(ACTIONS[l.action_type] || l.action_type)}</td><td>${pill(l.status)}</td><td class="small">${esc(l.detail)}</td></tr>`).join('') || '<tr><td colspan="5" class="empty">No steps run yet</td></tr>'}</tbody></table></div></div>`, 'wide');
}
function wfLogTab(t) { $$('.modal .tab').forEach((x) => x.classList.toggle('active', x.dataset.t === t)); $('#wfl-e').style.display = t === 'e' ? '' : 'none'; $('#wfl-l').style.display = t === 'l' ? '' : 'none'; }
async function wfStopEnr(wid, eid, btn) { if (await act(() => post(`/workflows/${wid}/enrollments/${eid}/stop`), 'Removed from workflow')) { btn.closest('tr').querySelector('td:nth-child(2)').innerHTML = pill('stopped'); btn.remove(); } }

// =====================================================================
// TEMPLATES
// =====================================================================
async function pageTemplates() {
  $('#topbar-right').innerHTML = `<button onclick="openTemplate()">${ic('plus')}New Template</button>`;
  const d = await api('/templates');
  S.templates = d.templates;
  $('#page').innerHTML = `<div class="card">${d.templates.length ? `<div class="table-wrap"><table><thead><tr><th>Name</th><th>Message</th><th></th></tr></thead><tbody>${d.templates.map((t) => `<tr><td><span class="link" onclick="openTemplate(${t.id})">${esc(t.name)}</span></td><td class="small" style="white-space:pre-wrap">${esc(t.body)}</td><td><div class="row" style="gap:4px;flex-wrap:nowrap"><button class="btn-sec btn-sm" onclick="openTemplate(${t.id})">Edit</button><button class="icon-btn" onclick="delTemplate(${t.id})">${ic('trash')}</button></div></td></tr>`).join('')}</tbody></table></div>` : '<div class="empty">No templates yet. Templates can be inserted into any message box with the ❐ Templates button.</div>'}</div>`;
}
function openTemplate(id) {
  const t = id ? S.templates.find((x) => x.id === id) : { name: '', body: '' };
  openModal(`${modalHead(id ? 'Edit template' : 'New SMS template')}<div class="fg"><label>Name</label><input id="tp-name" value="${esc(t.name)}"></div><div class="fg"><label>Message</label>${composer('tp-body', t.body, { rows: 5, noTemplates: true })}</div>
  <div class="modal-foot"><button class="btn-sec" onclick="closeModal(this)">Cancel</button><button id="tp-go">Save</button></div>`, 'wide');
  $('#tp-go').onclick = async (e) => { const body = { name: $('#tp-name').value.trim(), body: $('#tp-body').value.trim() }; if (await act(() => (id ? patch(`/templates/${id}`, body) : post('/templates', body)), 'Template saved')) { closeModal(e.target); pageTemplates(); } };
}
async function delTemplate(id) { if (confirm('Delete this template?') && await act(() => del(`/templates/${id}`), 'Deleted')) pageTemplates(); }

async function pageLinks() {
  $('#topbar-right').innerHTML = `<button onclick="openLink()">${ic('plus')}New Trigger Link</button>`;
  const d = await api('/trigger-links');
  S.links = d.links;
  $('#page').innerHTML = `<div class="card"><p class="muted small" style="margin-bottom:12px">Trigger links give every contact their own tracked link. Put one in a text, email, campaign or workflow (pick it from the <b>{ }</b> merge-field menu under <b>Trigger Links</b>). When someone clicks, it's logged on their contact, counted on the campaign, and can start a workflow with the <b>Trigger Link Clicked</b> trigger. Link previews from phones and email security scanners are ignored.</p>
    ${d.links.length ? `<div class="table-wrap"><table><thead><tr><th>Name</th><th>Goes to</th><th>Merge field</th><th>Clicked by</th><th>Total clicks</th><th></th></tr></thead><tbody>${d.links.map((l) => `<tr><td><span class="link" onclick="openLink(${l.id})"><b>${esc(l.name)}</b></span></td><td class="trunc small" style="max-width:280px"><a href="${esc(l.url)}" target="_blank" rel="noopener">${esc(l.url)}</a></td><td><span class="mono small">${esc(l.token)}</span> <button class="btn-sm btn-sec" onclick="navigator.clipboard.writeText('${esc(l.token)}').then(()=>toast('Copied'))">${ic('copy')}</button></td><td>${l.contacts.toLocaleString()} contact${l.contacts === 1 ? '' : 's'}</td><td>${l.clicks.toLocaleString()}</td><td><div class="row" style="gap:4px;flex-wrap:nowrap"><button class="btn-sm btn-sec" onclick="openLink(${l.id})">${ic('edit')}</button><button class="btn-sm btn-sec" onclick="delLink(${l.id})">${ic('trash')}</button></div></td></tr>`).join('')}</tbody></table></div>`
    : `<div class="empty"><div style="font-size:15px;margin-bottom:6px"><b>No trigger links yet</b></div>Create one for your booking page, website, review page or offer.<div style="margin-top:12px"><button onclick="openLink()">${ic('plus')}New Trigger Link</button></div></div>`}</div>
    <div class="card"><h3>Tips</h3><ul class="small muted" style="line-height:1.8;padding-left:18px"><li>Email links are tracked automatically (turn it off in Settings → Email). Text links are tracked only when you use a trigger link.</li><li>Changing a link's URL also updates links you've already sent.</li><li>Use <span class="mono">{Hi|Hey|Hello}</span> spintax in any text or email to vary the wording per contact.</li></ul></div>`;
}
function openLink(id) {
  const l = id ? S.links.find((x) => x.id === id) : { name: '', url: '' };
  openModal(`${modalHead(id ? 'Edit trigger link' : 'New trigger link')}<div class="fg"><label>Name</label><input id="lk-name" value="${esc(l.name)}" placeholder="e.g. Book a call"></div><div class="fg"><label>Destination URL</label><input id="lk-url" value="${esc(l.url)}" placeholder="https://…"></div>${id ? `<div class="hint">Merge field: <span class="mono">${esc(l.token)}</span></div>` : ''}
    <div class="modal-foot"><button class="btn-sec" onclick="closeModal(this)">Cancel</button><button id="lk-go">Save</button></div>`);
  $('#lk-go').onclick = async (e) => { const body = { name: $('#lk-name').value.trim(), url: $('#lk-url').value.trim() }; if (await act(() => (id ? patch(`/trigger-links/${id}`, body) : post('/trigger-links', body)), 'Link saved')) { closeModal(e.target); S.merge = (await api('/merge-fields')).groups; pageLinks(); } };
}
async function delLink(id) { if (confirm('Delete this trigger link? Links already sent keep working, but new messages can\'t use it.') && await act(() => del(`/trigger-links/${id}`), 'Deleted')) { S.merge = (await api('/merge-fields')).groups; pageLinks(); } }

// =====================================================================
// SITES & FUNNELS (website builder)
// =====================================================================
let SE = null; // site editor state
async function pageSites(parts) {
  if (parts && parts[0]) return siteEditor(+parts[0]);
  $('#topbar-right').innerHTML = `<button class="btn-sec" onclick="newSite('funnel')">${ic('layers')}New funnel</button><button onclick="newSite('website')">${ic('plus')}New website</button>`;
  const [d, st] = await Promise.all([api('/sites'), api('/settings')]);
  S.sitesMeta = d;
  const cards = d.sites.map((s) => `<div class="site-card">
      <div class="site-thumb" style="background:linear-gradient(135deg,${esc(s.theme.color)},#0b1020)"><span>${esc(s.name)}</span><em>${s.kind === 'funnel' ? 'Funnel' : 'Website'}</em></div>
      <div class="site-body"><div class="row" style="justify-content:space-between"><b class="link" onclick="location.hash='#/sites/${s.id}'">${esc(s.name)}</b>${s.status === 'published' ? '<span class="pill st-done">Live</span>' : '<span class="pill">Draft</span>'}</div>
      <div class="small muted trunc">${s.status === 'published' ? `<a href="${esc(s.url)}" target="_blank" rel="noopener">${esc(s.url.replace(/^https?:\/\//, ''))}</a>` : esc(s.url.replace(/^https?:\/\//, ''))}</div>
      <div class="site-stats"><span><b>${s.pages.length}</b> page${s.pages.length === 1 ? '' : 's'}</span><span><b>${s.views.toLocaleString()}</b> views</span><span><b>${s.leads.toLocaleString()}</b> leads</span></div>
      <div class="row" style="gap:6px"><button class="btn-sm" onclick="location.hash='#/sites/${s.id}'">${ic('edit')}Edit</button>${s.status === 'published' ? `<a class="btn btn-sm btn-sec" href="${esc(s.url)}" target="_blank" rel="noopener">${ic('link')}View</a>` : ''}<button class="btn-sm btn-sec" onclick="delSite(${s.id})">${ic('trash')}</button></div></div></div>`).join('');
  $('#page').innerHTML = `${d.sites.length ? `<div class="site-grid">${cards}</div>` : `<div class="card empty"><div style="font-size:40px">🌐</div><div style="font-size:17px;margin:6px 0"><b>Build a website or funnel in about a minute</b></div>
      <div class="muted" style="max-width:520px;margin:0 auto 14px">Describe the business and AI writes the whole site: headline, services, reviews, FAQ and a lead form that drops leads straight into your CRM. Edit anything after, then publish.</div>
      <div class="row" style="justify-content:center;gap:8px"><button onclick="newSite('website')">${ic('plus')}New website</button><button class="btn-sec" onclick="newSite('funnel')">${ic('layers')}New funnel</button></div></div>`}
    ${chatWidgetCard(st)}${d.is_admin ? '<div id="plat-ai"></div>' : ''}`;
  if (d.is_admin) loadPlatformAi();
}
function chatWidgetCard(s) {
  const code = `<script src="${location.origin}/widget/${s.widget_key}.js" async></script>`;
  return `<div class="card" style="max-width:900px"><h3>💬 Web chat widget</h3><p class="muted small" style="margin-bottom:10px">A "Text us" bubble for any website. Visitors leave their name, mobile number and question. They become a contact, the message lands in Conversations, and they get an instant text back so you can keep the conversation going by SMS. It's added to your KoldEmail sites automatically.</p>
    <label class="check" style="margin-bottom:10px"><input type="checkbox" id="cw-on" ${s.chat_widget_enabled ? 'checked' : ''}> Show the chat widget</label>
    <div class="grid2"><div class="fg"><label>Color</label><input id="cw-color" type="color" value="${esc(s.chat_widget_color || '#2563eb')}" style="height:40px;padding:4px"></div>
    <div class="fg"><label>Greeting</label><input id="cw-greet" value="${esc(s.chat_widget_greeting || '')}" placeholder="Hi there! Have a question? Text us here."></div></div>
    <div class="fg"><label>Instant text back</label>${composer('cw-reply', s.chat_widget_reply || '', { rows: 2, sms: true })}</div>
    <div class="row" style="gap:8px;margin-bottom:12px"><button onclick="saveSettings({chat_widget_enabled:$('#cw-on').checked?1:0,chat_widget_color:$('#cw-color').value,chat_widget_greeting:$('#cw-greet').value,chat_widget_reply:$('#cw-reply').value},'Chat widget saved')">Save</button></div>
    <div class="fg"><label>Put it on any other website (paste before &lt;/body&gt;)</label><div class="row" style="gap:6px;flex-wrap:nowrap"><input class="mono grow" readonly value="${esc(code)}" onclick="this.select()"><button class="btn-sec" onclick="navigator.clipboard.writeText(${esc(JSON.stringify(code))}).then(()=>toast('Copied'))">${ic('copy')}Copy</button></div></div></div>`;
}
async function loadPlatformAi() {
  const a = await api('/admin/ai');
  $('#plat-ai').innerHTML = `<div class="card" style="max-width:900px"><h3>✨ AI for all sub-accounts <span class="pill">Agency</span></h3><p class="muted small" style="margin-bottom:10px">Sub-accounts without their own AI key use this key to write websites and sections. Each one is limited to ${a.daily_limit} AI generations per day. A full website costs about 2–5¢ with Claude Haiku or GPT-4o-mini. ${a.used_30d} AI generations used this month.</p>
    <div class="grid-srv"><div class="fg"><label>API key ${a.key_set ? '<span class="pill st-done">Saved</span>' : ''}</label><input id="pa-key" type="password" placeholder="${a.key_set ? '•••••••• (leave blank to keep)' : 'sk-ant-… or sk-…'}" autocomplete="off"></div>
    <div class="fg"><label>Provider</label><select id="pa-prov"><option value="anthropic" ${a.provider === 'anthropic' ? 'selected' : ''}>Anthropic (Claude)</option><option value="openai" ${a.provider === 'openai' ? 'selected' : ''}>OpenAI</option></select></div>
    <div class="fg"><label>Model (optional)</label><input id="pa-model" value="${esc(a.model || '')}" placeholder="claude-haiku-4-5 / gpt-4o-mini"></div></div>
    <div class="row" style="gap:8px"><button onclick="savePlatformAi()">Save</button>${a.key_set ? '<button class="btn-sec" onclick="savePlatformAi(true)">Remove key</button>' : ''}</div></div>`;
}
async function savePlatformAi(clear) {
  const body = clear ? { clear_key: true } : { provider: $('#pa-prov').value, model: $('#pa-model').value.trim(), key: $('#pa-key').value.trim() };
  if (await act(() => patch('/admin/ai', body), clear ? 'Key removed' : 'Saved')) loadPlatformAi();
}
async function delSite(id) { if (confirm('Delete this site and all its pages? This can’t be undone.') && await act(() => del(`/sites/${id}`), 'Site deleted')) pageSites(); }
function newSite(kind) {
  const ai = S.sitesMeta ? S.sitesMeta.ai_ready : false;
  const st = S.settings || {};
  const m = openModal(`${modalHead(kind === 'funnel' ? 'New funnel' : 'New website')}
    <p class="muted small" style="margin-bottom:12px">${kind === 'funnel' ? 'A focused landing page that collects leads, plus a thank-you page with your booking calendar.' : 'A full website with Home, Services, About and Contact pages, each with a lead form.'}</p>
    <div class="grid2"><div class="fg"><label>Site name</label><input id="ns-name" placeholder="e.g. Waters Tree Service"></div><div class="fg"><label>Business name</label><input id="ns-biz" value="${esc(st.name || '')}"></div>
    <div class="fg"><label>What kind of business?</label><input id="ns-ind" placeholder="e.g. tree service, roofing, med spa"></div><div class="fg"><label>City / service area</label><input id="ns-city" placeholder="e.g. Tulsa, OK"></div>
    <div class="fg"><label>Services (comma separated)</label><input id="ns-svc" placeholder="Tree removal, Trimming, Stump grinding"></div><div class="fg"><label>Phone</label><input id="ns-phone" placeholder="(918) 555-0100"></div></div>
    <div class="fg"><label>Anything else? (offer, what makes them different, tone)</label><textarea id="ns-desc" rows="3" placeholder="Family owned since 1998, 24/7 emergency service, free estimates, 10% off for seniors…"></textarea></div>
    <div class="row" style="gap:14px;align-items:center;margin-bottom:6px"><div class="fg" style="margin:0"><label>Brand color</label><input id="ns-color" type="color" value="#16a34a" style="height:40px;width:70px;padding:4px"></div>
    <label class="check" style="margin-top:18px"><input type="checkbox" id="ns-ai" ${ai ? 'checked' : 'disabled'}> ✨ Write it with AI ${ai ? '' : '<span class="muted small">(add an AI key in Settings → AI first)</span>'}</label></div>
    <div class="modal-foot"><button class="btn-sec" onclick="closeModal(this)">Cancel</button><button id="ns-go">${ic('zap')}Build my ${kind === 'funnel' ? 'funnel' : 'site'}</button></div>`, 'wide');
  $('#ns-go').onclick = async (e) => {
    const name = $('#ns-name').value.trim() || $('#ns-biz').value.trim();
    if (!name) return toast('Name your site', 'err');
    const useAi = $('#ns-ai').checked;
    e.target.disabled = true; e.target.innerHTML = useAi ? '✨ Writing your site… (20–60s)' : 'Building…';
    const r = await act(() => post('/sites', { kind, name, business: $('#ns-biz').value.trim(), industry: $('#ns-ind').value.trim(), city: $('#ns-city').value.trim(), services: $('#ns-svc').value.trim(), phone: $('#ns-phone').value.trim(), description: $('#ns-desc').value.trim(), color: $('#ns-color').value, use_ai: useAi }));
    if (!r) { e.target.disabled = false; e.target.textContent = 'Try again'; return; }
    closeModal(m);
    if (r.ai_note) toast(r.ai_note, 'err'); else toast(r.used_ai ? '✨ Your site is ready — review it and hit Publish' : 'Site created — edit it and hit Publish');
    location.hash = `#/sites/${r.site.id}`;
  };
}

// ---- editor ----
async function siteEditor(id) {
  const [d, meta] = await Promise.all([api(`/sites/${id}`), S.sitesMeta ? Promise.resolve(S.sitesMeta) : api('/sites')]);
  S.sitesMeta = meta;
  const s = d.site;
  SE = { site: s, pageId: (SE && SE.site.id === id && s.pages.some((p) => p.id === SE.pageId)) ? SE.pageId : s.pages[0].id, theme: { ...s.theme }, settings: { ...s.settings }, sel: null, tab: 'sections', dirty: false, device: 'desktop' };
  SE.blocks = JSON.parse(JSON.stringify(s.pages.find((p) => p.id === SE.pageId).blocks));
  $('#page-title').innerHTML = `<span class="link" onclick="location.hash='#/sites'">Sites</span> <span class="muted">/</span> ${esc(s.name)}`;
  renderSiteTop();
  $('#page').innerHTML = `<div class="se"><div class="se-left" id="se-left"></div><div class="se-right"><div class="se-frame-wrap" id="se-wrap"><iframe id="se-frame" sandbox="allow-scripts allow-popups" title="Preview"></iframe></div></div></div>`;
  renderSELeft(); sePreview(true);
}
function renderSiteTop() {
  const s = SE.site;
  $('#topbar-right').innerHTML = `<select id="se-page" onchange="seSwitchPage(+this.value)" style="width:auto">${s.pages.map((p) => `<option value="${p.id}" ${p.id === SE.pageId ? 'selected' : ''}>${esc(p.title)}${p.path ? ` (/${esc(p.path)})` : ' (home)'}</option>`).join('')}</select>
    <div class="seg"><button class="${SE.device === 'desktop' ? 'on' : ''}" onclick="SE.device='desktop';renderSiteTop();$('#se-wrap').className='se-frame-wrap';seFit()">🖥</button><button class="${SE.device === 'mobile' ? 'on' : ''}" onclick="SE.device='mobile';renderSiteTop();$('#se-wrap').className='se-frame-wrap mobile';seFit()">📱</button></div>
    <button class="btn-sec" id="se-save" onclick="seSave()">${SE.dirty ? 'Save' : 'Saved'}</button>
    ${s.status === 'published' ? `<a class="btn btn-sec" href="${esc(s.url)}${sePage().path ? '/' + esc(sePage().path) : ''}" target="_blank" rel="noopener">${ic('link')}View live</a><button class="btn-sec" onclick="sePublish('draft')">Unpublish</button>` : `<button onclick="sePublish('published')">${ic('send')}Publish</button>`}`;
}
function seMark() { SE.dirty = true; const b = $('#se-save'); if (b) b.textContent = 'Save'; }
function sePage() { return SE.site.pages.find((p) => p.id === SE.pageId); }
function seBT(t) { return S.sitesMeta.block_types[t]; }
function blockSummary(b) { return b.headline || b.title || (b.items && b.items[0] && (b.items[0].title || b.items[0].q || b.items[0].text || b.items[0].value)) || ''; }
function renderSELeft() {
  const el = $('#se-left');
  const tabs = `<div class="se-tabs">${[['sections', 'Sections'], ['design', 'Design'], ['settings', 'Settings']].map(([k, l]) => `<button class="${SE.tab === k ? 'on' : ''}" onclick="SE.tab='${k}';SE.sel=null;renderSELeft()">${l}</button>`).join('')}</div>`;
  if (SE.tab === 'sections' && SE.sel !== null && SE.blocks[SE.sel]) { el.innerHTML = tabs + seBlockEditor(SE.sel); return; }
  if (SE.tab === 'design') { el.innerHTML = tabs + seDesign(); return; }
  if (SE.tab === 'settings') { el.innerHTML = tabs + seSettings(); return; }
  el.innerHTML = tabs + `<div class="se-list">${SE.blocks.map((b, i) => { const bt = seBT(b.type) || { label: b.type, icon: '▫' }; return `<div class="se-item" onclick="SE.sel=${i};renderSELeft();seScrollTo('${esc(b.id)}')">
      <span class="se-ico">${bt.icon}</span><div class="grow" style="min-width:0"><div><b>${esc(bt.label)}</b></div><div class="small muted trunc">${esc(blockSummary(b))}</div></div>
      <div class="se-acts" onclick="event.stopPropagation()"><button class="icon-btn" title="Move up" ${i ? '' : 'disabled'} onclick="seMove(${i},-1)">↑</button><button class="icon-btn" title="Move down" ${i < SE.blocks.length - 1 ? '' : 'disabled'} onclick="seMove(${i},1)">↓</button><button class="icon-btn" title="Duplicate" onclick="seDup(${i})">${ic('copy')}</button><button class="icon-btn" title="Delete" onclick="seDel(${i})">${ic('trash')}</button></div></div>`; }).join('') || '<div class="muted small" style="padding:14px">No sections yet.</div>'}</div>
    <button class="btn-sec" style="width:100%;margin-top:10px" onclick="seAddMenu()">${ic('plus')}Add section</button>
    <div class="hint" style="margin-top:12px">Click a section to edit it. Changes show on the right right away. Hit <b>Save</b> when you're done, then <b>Publish</b>.</div>`;
}
function seScrollTo(id) { SE.scrollTo = id; sePreview(); }
function seMove(i, dir) { const b = SE.blocks.splice(i, 1)[0]; SE.blocks.splice(i + dir, 0, b); seMark(); renderSELeft(); sePreview(); }
function seDup(i) { const b = JSON.parse(JSON.stringify(SE.blocks[i])); b.id = Math.random().toString(36).slice(2, 10); SE.blocks.splice(i + 1, 0, b); seMark(); renderSELeft(); sePreview(); }
function seDel(i) { if (!confirm('Delete this section?')) return; SE.blocks.splice(i, 1); seMark(); renderSELeft(); sePreview(); }
const SE_DEFAULTS = {
  hero: { headline: 'Your headline here', subheadline: 'One sentence on why customers should pick you.', button_text: 'Get a free quote', button_link: '#quote', style: 'gradient' },
  features: { title: 'Our services', items: [{ icon: '⭐', title: 'Service one', text: 'Short description.' }, { icon: '🛠', title: 'Service two', text: 'Short description.' }, { icon: '✅', title: 'Service three', text: 'Short description.' }] },
  text: { title: 'About us', body: 'Tell your story here.' }, stats: { items: [{ value: '500+', label: 'Happy customers' }, { value: '5★', label: 'Average rating' }, { value: '24h', label: 'Response time' }] },
  testimonials: { title: 'What customers say', items: [{ quote: 'Fantastic service from start to finish.', name: 'Sarah M.', detail: '' }] }, gallery: { title: 'Our work', items: [] },
  pricing: { title: 'Pricing', items: [{ name: 'Basic', price: '$99', period: '', features: 'Feature one\nFeature two', button_text: 'Get started', button_link: '#quote' }, { name: 'Pro', price: '$199', period: '', features: 'Everything in Basic\nFeature three', button_text: 'Get started', button_link: '#quote', featured: true }] },
  faq: { title: 'Frequently asked questions', items: [{ q: 'Do you offer free estimates?', a: 'Yes, always free.' }] }, cta: { headline: 'Ready to get started?', text: '', button_text: 'Get a free quote', button_link: '#quote' },
  form: { id: 'quote', title: 'Get your free quote', text: 'We’ll text you back within minutes.', show_email: true, show_message: true, button_text: 'Send', tags: 'website lead' },
  calendar: { title: 'Book a time', text: '' }, video: { title: '', url: '' }, contact: { title: 'Contact us', phone: '', email: '', address: '', hours: '', show_map: true }, logos: { title: '', items: [{ text: 'Licensed & insured' }, { text: 'Free estimates' }] },
};
function seAddMenu() {
  const bts = S.sitesMeta.block_types;
  const m = openModal(`${modalHead('Add a section')}<div class="se-add">${Object.entries(bts).map(([k, b]) => `<button class="btn-sec" data-t="${k}"><span style="font-size:22px">${b.icon}</span><span>${esc(b.label)}</span></button>`).join('')}</div>`);
  $$('.se-add button', m).forEach((b) => b.onclick = () => { const t = b.dataset.t; const nb = { type: t, id: Math.random().toString(36).slice(2, 10), ...JSON.parse(JSON.stringify(SE_DEFAULTS[t] || {})) }; if (t === 'form' && SE.blocks.some((x) => x.id === 'quote')) nb.id = 'form-' + nb.id; SE.blocks.push(nb); SE.sel = SE.blocks.length - 1; closeModal(m); seMark(); renderSELeft(); seScrollTo(nb.id); });
}
function seGet(path) { return path.split('.').reduce((o, k) => (o == null ? undefined : o[k]), SE.blocks); }
function seSet(path, val) { const ks = path.split('.'); const last = ks.pop(); const o = ks.reduce((x, k) => x[k], SE.blocks); o[last] = val; seMark(); sePreview(); }
function seField(f, path) {
  const v = seGet(path);
  const id = 'sef-' + path.replace(/\./g, '-');
  const inp = `data-path="${path}"`;
  if (f.type === 'checkbox') return `<label class="check" style="margin:4px 0 10px"><input type="checkbox" ${inp} ${v ? 'checked' : ''}> ${esc(f.label)}</label>`;
  let ctl;
  if (f.type === 'textarea') ctl = `<textarea id="${id}" rows="3" ${inp}>${esc(v || '')}</textarea>`;
  else if (f.type === 'select') ctl = `<select ${inp}>${f.options.map((o) => `<option ${o === (v || f.options[0]) ? 'selected' : ''}>${o}</option>`).join('')}</select>`;
  else if (f.type === 'form') ctl = `<select ${inp}><option value="">This site's form (${esc(SE.settings.form_key || '')})</option>${S.sitesMeta.forms.map((x) => `<option value="${esc(x.form_key)}" ${x.form_key === v ? 'selected' : ''}>${esc(x.name)}</option>`).join('')}</select>`;
  else if (f.type === 'calendar') ctl = S.sitesMeta.calendars.length ? `<select ${inp}><option value="">First calendar</option>${S.sitesMeta.calendars.map((x) => `<option value="${esc(x.slug)}" ${x.slug === v ? 'selected' : ''}>${esc(x.name)}</option>`).join('')}</select>` : '<div class="hint">Create a calendar under Calendars first.</div>';
  else if (f.type === 'image') ctl = `<div class="row" style="gap:6px;flex-wrap:nowrap"><input id="${id}" ${inp} value="${esc(v || '')}" placeholder="https://… or upload"><button type="button" class="btn-sec btn-sm" onclick="seUpload('${path}')">${ic('upload')}</button></div>${v ? `<img src="${esc(v)}" class="se-imgprev" alt="">` : ''}`;
  else if (f.type === 'link') ctl = `<input id="${id}" ${inp} value="${esc(v || '')}" placeholder="#quote, /contact, tel:+1…, https://…" list="se-links">`;
  else ctl = `<input id="${id}" ${inp} value="${esc(v || '')}">`;
  return `<div class="fg"><label>${esc(f.label)}</label>${ctl}</div>`;
}
function seBlockEditor(i) {
  const b = SE.blocks[i]; const bt = seBT(b.type);
  const pages = SE.site.pages.map((p) => `<option value="/${esc(p.path)}">`).join('') + SE.blocks.filter((x) => x.id).map((x) => `<option value="#${esc(x.id)}">`).join('');
  let html = `<div class="row" style="justify-content:space-between;margin-bottom:10px"><button class="btn-sec btn-sm" onclick="SE.sel=null;renderSELeft()">← All sections</button><b>${bt.icon} ${esc(bt.label)}</b></div><datalist id="se-links">${pages}</datalist><div id="se-fields">`;
  for (const f of bt.fields) {
    if (f.type === 'items') {
      html += `<div class="section-title">${esc(f.label)}</div>${(b.items || []).map((it, j) => `<div class="se-itemcard"><div class="row" style="justify-content:space-between"><span class="small muted">#${j + 1}</span><div><button class="icon-btn" ${j ? '' : 'disabled'} onclick="seItemMove(${i},${j},-1)">↑</button><button class="icon-btn" onclick="seItemDel(${i},${j})">${ic('trash')}</button></div></div>${f.item_fields.map((sf) => seField(sf, `${i}.items.${j}.${sf.key}`)).join('')}</div>`).join('')}
        <button class="btn-sec btn-sm" onclick="seItemAdd(${i})">${ic('plus')}Add</button>`;
    } else html += seField(f, `${i}.${f.key}`);
  }
  html += `<div class="fg" style="margin-top:12px"><label>Section ID (for links like #quote)</label><input data-path="${i}.id" value="${esc(b.id || '')}"></div></div>`;
  if (S.sitesMeta.ai_ready) html += `<div class="se-ai"><div class="section-title">✨ Rewrite with AI</div><div class="row" style="gap:6px;flex-wrap:nowrap"><input id="se-ai-ins" placeholder="e.g. punchier, mention 24/7 emergency service"><button class="btn-sm" id="se-ai-go" onclick="seAiBlock(${i})">Rewrite</button></div></div>`;
  setTimeout(() => {
    const box = $('#se-fields'); if (!box) return;
    box.oninput = (e) => { const p = e.target.dataset.path; if (!p || e.target.type === 'checkbox') return; seSet(p, e.target.value); };
    box.onchange = (e) => { const p = e.target.dataset.path; if (!p) return; if (e.target.type === 'checkbox') seSet(p, e.target.checked); if (/\.(image)$/.test(p) || e.target.tagName === 'SELECT') renderSELeft(); };
  });
  return html;
}
function seItemAdd(i) { const bt = seBT(SE.blocks[i].type); const f = bt.fields.find((x) => x.type === 'items'); SE.blocks[i].items = SE.blocks[i].items || []; SE.blocks[i].items.push(Object.fromEntries(f.item_fields.map((sf) => [sf.key, sf.type === 'checkbox' ? false : '']))); seMark(); renderSELeft(); sePreview(); }
function seItemDel(i, j) { SE.blocks[i].items.splice(j, 1); seMark(); renderSELeft(); sePreview(); }
function seItemMove(i, j, d) { const it = SE.blocks[i].items.splice(j, 1)[0]; SE.blocks[i].items.splice(j + d, 0, it); seMark(); renderSELeft(); sePreview(); }
function seUpload(path) {
  const inp = document.createElement('input'); inp.type = 'file'; inp.accept = 'image/png,image/jpeg,image/gif,image/webp';
  inp.onchange = async () => { const fd = new FormData(); fd.append('file', inp.files[0]); const r = await act(() => api('/uploads', { method: 'POST', body: fd }), 'Uploaded'); if (!r) return;
    if (path === 'theme.logo') { SE.theme.logo = r.url; seMark(); renderSELeft(); sePreview(); } else { seSet(path, r.url); renderSELeft(); } };
  inp.click();
}
async function seAiBlock(i) {
  const btn = $('#se-ai-go'); btn.disabled = true; btn.textContent = 'Writing…';
  const r = await act(() => post(`/sites/${SE.site.id}/ai-block`, { block: SE.blocks[i], instruction: $('#se-ai-ins').value.trim() }));
  if (r) { SE.blocks[i] = r.block; seMark(); toast('Section rewritten — Save to keep it'); renderSELeft(); sePreview(); } else { btn.disabled = false; btn.textContent = 'Rewrite'; }
}
function seDesign() {
  const sw = ['#2563eb', '#16a34a', '#dc2626', '#ea580c', '#9333ea', '#0891b2', '#111827', '#ca8a04', '#db2777', '#0f766e'];
  return `<div class="fg"><label>Brand color</label><div class="row" style="gap:6px;flex-wrap:wrap">${sw.map((c) => `<button class="se-sw ${SE.theme.color === c ? 'on' : ''}" style="background:${c}" onclick="SE.theme.color='${c}';seMark();renderSELeft();sePreview()"></button>`).join('')}<input type="color" value="${esc(SE.theme.color)}" onchange="SE.theme.color=this.value;seMark();renderSELeft();sePreview()" style="width:44px;height:32px;padding:2px"></div></div>
    <div class="fg"><label>Font</label><select onchange="SE.theme.font=this.value;seMark();sePreview()">${S.sitesMeta.fonts.map((f) => `<option ${f === SE.theme.font ? 'selected' : ''}>${f}</option>`).join('')}</select></div>
    <label class="check" style="margin-bottom:12px"><input type="checkbox" ${SE.theme.dark ? 'checked' : ''} onchange="SE.theme.dark=this.checked;seMark();sePreview()"> Dark mode</label>
    <div class="fg"><label>Logo</label><div class="row" style="gap:6px;flex-wrap:nowrap"><input value="${esc(SE.theme.logo || '')}" placeholder="https://… or upload" onchange="SE.theme.logo=this.value;seMark();sePreview()"><button class="btn-sec btn-sm" onclick="seUpload('theme.logo')">${ic('upload')}</button>${SE.theme.logo ? `<button class="btn-sec btn-sm" onclick="SE.theme.logo='';seMark();renderSELeft();sePreview()">${ic('x')}</button>` : ''}</div>${SE.theme.logo ? `<img src="${esc(SE.theme.logo)}" class="se-imgprev" alt="">` : ''}</div>`;
}
function seSettings() {
  const s = SE.site, st = SE.settings, p = sePage();
  const base = s.url.replace(/\/s\/[^/]+$/, '/s/');
  return `<div class="section-title">This page</div>
    <div class="fg"><label>Page name</label><input id="sp-title" value="${esc(p.title)}"></div>
    ${p.path !== '' ? `<div class="fg"><label>Page address</label><div class="row" style="gap:4px;flex-wrap:nowrap"><span class="small muted">/${esc(s.slug)}/</span><input id="sp-path" value="${esc(p.path)}"></div></div>` : ''}
    <div class="fg"><label>SEO description</label><textarea id="sp-seo" rows="2">${esc(p.seo_description || '')}</textarea></div>
    <div class="row" style="gap:6px;margin-bottom:16px"><button class="btn-sm" onclick="seSavePageMeta()">Save page</button><button class="btn-sm btn-sec" onclick="seAddPage()">${ic('plus')}New page</button>${p.path !== '' ? `<button class="btn-sm btn-sec" onclick="seDelPage()">${ic('trash')}Delete page</button>` : ''}</div>
    <div class="section-title">Site</div>
    <div class="fg"><label>Site name</label><input id="ss-name" value="${esc(s.name)}"></div>
    <div class="fg"><label>Web address</label><div class="row" style="gap:4px;flex-wrap:nowrap"><span class="small muted" style="white-space:nowrap">${esc(base.replace(/^https?:\/\//, ''))}</span><input id="ss-slug" value="${esc(s.slug)}"></div></div>
    <div class="fg"><label>Business name (top-left)</label><input id="ss-brand" value="${esc(st.brand || '')}"></div>
    <div class="fg"><label>Phone (header button + mobile call bar)</label><input id="ss-phone" value="${esc(st.phone || '')}"></div>
    <div class="fg"><label>Address (footer)</label><input id="ss-addr" value="${esc(st.address || '')}"></div>
    <div class="fg"><label>Leads go to form</label><select id="ss-form">${S.sitesMeta.forms.map((x) => `<option value="${esc(x.form_key)}" ${x.form_key === st.form_key ? 'selected' : ''}>${esc(x.name)}</option>`).join('')}</select><div class="hint">Use Workflows → "Form Submitted" to text new leads instantly.</div></div>
    <label class="check"><input type="checkbox" id="ss-callbar" ${st.callbar !== false ? 'checked' : ''}> Sticky "Call / Text" bar on phones</label>
    <label class="check" style="margin-bottom:10px"><input type="checkbox" id="ss-chat" ${st.chat_widget !== false ? 'checked' : ''}> Show web chat widget</label>
    <div class="fg"><label>SEO title</label><input id="ss-seot" value="${esc(st.seo_title || '')}"></div>
    <div class="fg"><label>SEO description</label><textarea id="ss-seod" rows="2">${esc(st.seo_description || '')}</textarea></div>
    <button onclick="seSaveSite()">Save site settings</button>`;
}
async function seSaveSite() {
  const body = { name: $('#ss-name').value, slug: $('#ss-slug').value, settings: { brand: $('#ss-brand').value, phone: $('#ss-phone').value, address: $('#ss-addr').value, form_key: $('#ss-form').value, callbar: $('#ss-callbar').checked, chat_widget: $('#ss-chat').checked, seo_title: $('#ss-seot').value, seo_description: $('#ss-seod').value } };
  const r = await act(() => patch(`/sites/${SE.site.id}`, body), 'Site settings saved');
  if (r) { SE.site = { ...r.site, pages: SE.site.pages.map((p) => ({ ...p, ...(r.site.pages.find((x) => x.id === p.id) || {}), blocks: p.blocks })) }; SE.settings = { ...r.site.settings }; $('#page-title').innerHTML = `<span class="link" onclick="location.hash='#/sites'">Sites</span> <span class="muted">/</span> ${esc(r.site.name)}`; renderSiteTop(); sePreview(); }
}
async function seSavePageMeta() {
  const body = { title: $('#sp-title').value, seo_description: $('#sp-seo').value }; if ($('#sp-path')) body.path = $('#sp-path').value;
  if (await act(() => patch(`/sites/${SE.site.id}/pages/${SE.pageId}`, body), 'Page saved')) { await seSave(true); siteEditor(SE.site.id); }
}
async function seAddPage() {
  const title = prompt('Page name (e.g. Services, Gallery, Thank you)'); if (!title) return;
  await seSave(true);
  const r = await act(() => post(`/sites/${SE.site.id}/pages`, { title }), 'Page added'); if (r) { SE.pageId = r.id; SE.tab = 'sections'; siteEditor(SE.site.id); }
}
async function seDelPage() { if (!confirm('Delete this page?')) return; if (await act(() => del(`/sites/${SE.site.id}/pages/${SE.pageId}`), 'Page deleted')) { SE.pageId = null; siteEditor(SE.site.id); } }
async function seSave(quiet) {
  const ok = await act(() => Promise.all([patch(`/sites/${SE.site.id}/pages/${SE.pageId}`, { blocks: SE.blocks }), patch(`/sites/${SE.site.id}`, { theme: SE.theme })]), quiet ? undefined : 'Saved');
  if (ok) { SE.dirty = false; sePage().blocks = JSON.parse(JSON.stringify(SE.blocks)); SE.site.theme = { ...SE.theme }; renderSiteTop(); }
  return ok;
}
async function sePublish(status) {
  if (SE.dirty && !(await seSave(true))) return;
  const r = await act(() => patch(`/sites/${SE.site.id}`, { status }), status === 'published' ? '🎉 Your site is live!' : 'Site unpublished');
  if (r) { SE.site.status = r.site.status; renderSiteTop(); if (status === 'published') window.open(SE.site.url, '_blank'); }
}
async function seSwitchPage(pid) {
  if (SE.dirty && !(await seSave(true))) return;
  SE.pageId = pid; SE.sel = null; SE.blocks = JSON.parse(JSON.stringify(sePage().blocks)); renderSELeft(); renderSiteTop(); sePreview(true);
}
let _seT = null;
function seFit() {
  const w = $('#se-wrap'), f = $('#se-frame'); if (!w || !f) return;
  if (SE.device === 'mobile') { f.style.cssText = ''; return; }
  const W = 1280, s = Math.min(1, w.clientWidth / W);
  f.style.cssText = `width:${W}px;height:${w.clientHeight / s}px;transform:scale(${s});transform-origin:0 0;flex:none`;
}
window.addEventListener('resize', () => { if (SE && $('#se-frame')) seFit(); });
function sePreview(now) {
  clearTimeout(_seT);
  _seT = setTimeout(async () => {
    if (!SE) return;
    const r = await fetch(`/api/sites/${SE.site.id}/render`, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ page_id: SE.pageId, blocks: SE.blocks, theme: SE.theme }) });
    let html = await r.text();
    if (SE.scrollTo) { html = html.replace('</body>', `<script>document.getElementById(${JSON.stringify(SE.scrollTo)})?.scrollIntoView();<\/script></body>`); SE.scrollTo = null; }
    const f = $('#se-frame'); if (!f) return;
    seFit();
    f.srcdoc = html.replace('</body>', `<script>addEventListener('click',e=>{const a=e.target.closest('a');if(a&&!a.getAttribute('href').startsWith('#')){e.preventDefault()}},true)<\/script></body>`);
  }, now ? 0 : 350);
}

// =====================================================================
// REPUTATION
// =====================================================================
async function pageReputation() {
  const d = await api('/reputation');
  const stars = (n) => '★'.repeat(n) + '<span style="opacity:.25">' + '★'.repeat(5 - n) + '</span>';
  $('#topbar-right').innerHTML = `<button onclick="location.hash='#/contacts'">${ic('send')}Send review requests</button>`;
  $('#page').innerHTML = `<div class="stats">
      <div class="stat"><div class="stat-num">${d.sent}</div><div class="stat-label">Requests sent</div></div>
      <div class="stat"><div class="stat-num">${d.opened}</div><div class="stat-label">Opened</div></div>
      <div class="stat"><div class="stat-num" style="color:#f5b301">${d.avg_rating ? d.avg_rating.toFixed(1) + '★' : '—'}</div><div class="stat-label">Average rating (${d.rated})</div></div>
      <div class="stat"><div class="stat-num" style="color:var(--ok)">${d.to_google}</div><div class="stat-label">Sent to Google</div></div>
      <div class="stat"><div class="stat-num" style="color:var(--danger)">${d.private}</div><div class="stat-label">Private feedback</div></div></div>
    <div class="card" style="max-width:900px"><h3>Review requests</h3><p class="muted small" style="margin-bottom:12px">Customers get a text with a personal link and tap 1–5 stars. Happy customers (at or above your threshold) go straight to your Google review page. Unhappy customers leave private feedback instead: it's saved to the contact, tagged <b>unhappy customer</b>, and emailed to you so you can make it right before it ever hits Google.</p>
      <div class="fg"><label>Your Google review link</label><input id="rv-link" value="${esc(d.review_link)}" placeholder="https://g.page/r/…/review"><div class="hint">Google your business name → in your Business Profile click <b>Ask for reviews</b> (or "Get more reviews") → copy the link.</div></div>
      <div class="fg"><label>Send to Google when rating is at least</label><select id="rv-th">${[5, 4, 3].map((n) => `<option value="${n}" ${d.review_threshold === n ? 'selected' : ''}>${n} stars</option>`).join('')}</select></div>
      <div class="fg"><label>Message</label>${composer('rv-msg', d.review_message, { rows: 3, sms: true })}<div class="hint"><span class="mono">{{review_link}}</span> becomes the contact's personal rating link.</div></div>
      <button onclick="saveSettings({review_link:$('#rv-link').value.trim(),review_threshold:+$('#rv-th').value,review_message:$('#rv-msg').value},'Saved').then(()=>pageReputation())">Save</button>
      <div class="hint" style="margin-top:12px">To send: select contacts on <b>Contacts</b> → <b>Request review</b>. To automate it, add the <b>Send review request</b> step to a workflow (e.g. when an opportunity is marked Won). Use the <b>Review Rating Submitted</b> trigger to act on happy or unhappy customers.</div></div>
    <div class="card"><h3>Recent</h3>${d.recent.length ? `<div class="table-wrap"><table><thead><tr><th>Contact</th><th>Sent</th><th>Status</th><th>Rating</th><th>Feedback</th></tr></thead><tbody>${d.recent.map((r) => `<tr><td><span class="link" onclick="openContact(${r.contact_id})">${esc(r.contact_name || r.phone || 'Contact')}</span></td><td class="small">${fmtDate(r.sent_at)}</td>
      <td>${r.went_to_google ? '<span class="pill st-done">Sent to Google</span>' : r.feedback ? '<span class="pill st-failed">Private feedback</span>' : r.rating ? '<span class="pill">Rated</span>' : r.opened_at ? '<span class="pill">Opened</span>' : '<span class="pill">Sent</span>'}</td>
      <td style="color:#f5b301;white-space:nowrap">${r.rating ? stars(r.rating) : ''}</td><td class="small">${esc(r.feedback || '')}</td></tr>`).join('')}</tbody></table></div>` : '<div class="empty">No review requests yet.</div>'}</div>`;
}
function bulkReview() {
  openModal(`${modalHead(`Request reviews from ${selCount().toLocaleString()} contacts`)}<div class="fg"><label>Send by</label><select id="br-ch"><option value="sms">Text message</option><option value="email">Email</option></select></div><div class="hint">Uses the message from Reputation. Contacts on DND are skipped.</div>
    <div class="modal-foot"><button class="btn-sec" onclick="closeModal(this)">Cancel</button><button id="br-go">${ic('star')}Send</button></div>`);
  $('#br-go').onclick = async (e) => { if (await bulkRun({ action: 'send_review_request', channel: $('#br-ch').value }, (r) => `Sending ${r.queued.toLocaleString()} review requests`)) closeModal(e.target); };
}

// =====================================================================
// FORMS
// =====================================================================
async function pageForms() {
  $('#topbar-right').innerHTML = `<button onclick="openForm()">${ic('plus')}New Form</button>`;
  const d = await api('/forms');
  S.forms = d.forms;
  $('#page').innerHTML = `<div class="card"><p class="muted" style="margin-bottom:12px">Point any website form, Zapier, Facebook lead tool, etc. at a form's webhook URL. Known fields (first_name, last_name, name, phone, email, company, address, city, state, zip, custom field keys) are saved to the contact; anything else is saved as a note. Contacts are de-duplicated by phone/email.</p>
  ${d.forms.map((f) => `<div class="card" style="background:var(--card2)"><div class="card-head"><h3>${esc(f.name)}</h3><div class="row"><span class="muted small">${f.submissions} submission${f.submissions === 1 ? '' : 's'}</span><button class="btn-sec btn-sm" onclick="openForm('${esc(f.form_key)}')">Edit</button><button class="btn-sec btn-sm" onclick="formEmbed('${esc(f.form_key)}')">Embed code</button><button class="icon-btn" onclick="delForm('${esc(f.form_key)}')">${ic('trash')}</button></div></div>
  <div class="code-box">${esc(f.url)}</div>${f.auto_reply ? `<div class="small muted" style="margin-top:8px">Auto-reply SMS: ${esc(f.auto_reply)}</div>` : ''}</div>`).join('') || '<div class="empty">No forms yet</div>'}</div>`;
}
function openForm(key) {
  const f = key ? S.forms.find((x) => x.form_key === key) : { name: '', auto_reply: '' };
  openModal(`${modalHead(key ? 'Edit form' : 'New form')}<div class="fg"><label>Form name</label><input id="fm-name" value="${esc(f.name)}" placeholder="Website quote request"></div>
  <div class="fg"><label>Instant SMS auto-reply (optional)</label>${composer('fm-reply', f.auto_reply || '', { rows: 3 })}<div class="hint">Sent right away if the submission includes a phone number. Leave blank for none.</div></div>
  <div class="modal-foot"><button class="btn-sec" onclick="closeModal(this)">Cancel</button><button id="fm-go">Save</button></div>`, 'wide');
  $('#fm-go').onclick = async (e) => { const body = { name: $('#fm-name').value.trim(), auto_reply: $('#fm-reply').value.trim() }; if (await act(() => (key ? patch(`/forms/${key}`, body) : post('/forms', body)), 'Form saved')) { closeModal(e.target); pageForms(); } };
}
async function delForm(key) { if (confirm('Delete this form? Its webhook URL will stop working.') && await act(() => del(`/forms/${key}`), 'Deleted')) pageForms(); }
function formEmbed(key) {
  const f = S.forms.find((x) => x.form_key === key);
  const html = `<form action="${f.url}" method="POST">\n  <input name="first_name" placeholder="First name" required>\n  <input name="last_name" placeholder="Last name">\n  <input name="phone" type="tel" placeholder="Phone" required>\n  <input name="email" type="email" placeholder="Email">\n  <textarea name="message" placeholder="How can we help?"></textarea>\n  <input type="hidden" name="redirect" value="https://your-site.com/thank-you">\n  <button type="submit">Send</button>\n</form>`;
  openModal(`${modalHead('Embed this form')}<p class="muted small" style="margin-bottom:8px">Paste into any web page. Add more inputs named after your custom field keys to fill custom fields.</p><div class="code-box" id="emb">${esc(html)}</div><div class="modal-foot"><button onclick="navigator.clipboard.writeText(document.getElementById('emb').textContent).then(()=>toast('Copied'))">Copy</button></div>`, 'wide');
}

// =====================================================================
// SETTINGS
// =====================================================================
const TZS = ['America/New_York', 'America/Chicago', 'America/Denver', 'America/Phoenix', 'America/Los_Angeles', 'America/Anchorage', 'Pacific/Honolulu', 'America/Puerto_Rico', 'America/Toronto', 'America/Vancouver', 'Europe/London', 'Europe/Berlin', 'Australia/Sydney', 'UTC'];
const SET_TABS = [['business', 'Business Profile'], ['phone', 'Phone & SMS'], ['email', 'Email'], ['integrations', 'Integrations'], ['highlevel', 'Import from HighLevel'], ['ai', 'AI Assistant'], ['fields', 'Custom Fields'], ['tags', 'Tags'], ['team', 'Team'], ['accounts', 'Sub-Accounts'], ['appearance', 'Appearance'], ['api', 'API & Webhooks']];
async function pageSettings(args) {
  const tab = SET_TABS.find((t) => t[0] === args[0]) ? args[0] : 'business';
  const s = await api('/settings');
  S.settings = s;
  $('#page').innerHTML = `<div class="tabs">${SET_TABS.map(([k, l]) => `<a class="tab ${k === tab ? 'active' : ''}" href="#/settings/${k}" style="text-decoration:none">${l}</a>`).join('')}</div><div id="set-body"></div>`;
  await ({ business: setBusiness, phone: setPhone, email: setEmail, integrations: setIntegrations, highlevel: setHighLevel, ai: setAI, fields: setFields, tags: setTags, team: setTeam, accounts: setAccounts, appearance: setAppearance, api: setApi })[tab](s);
}
async function saveSettings(body, msg = 'Saved') { const r = await act(() => patch('/settings', body), msg); if (r) { S.settings = await api('/settings'); loadAccounts(); } return r; }
function setAppearance() {
  $('#set-body').innerHTML = `<div class="card" style="max-width:560px"><h3>Appearance</h3><p class="muted small" style="margin-bottom:14px">Pick a theme and accent color. Saved on this device — you can also change it any time from the palette button at the bottom of the sidebar.</p><div id="appearance-body">${themePickerHtml(getTheme())}</div></div>`;
}
// ---------- Settings: Import from HighLevel ----------
const HL = { token: '', loc: '', pv: null, timer: null };
const HL_NOTES = { profile: 'Fills in blank business details only', custom_fields: 'Creates any fields you don\'t have yet', tags: 'Including tags no contact is using',
  contacts: 'With tags, custom field values and opt-outs (DND)', pipelines: 'Pipelines, stages and every opportunity', calendars: 'Name, description and appointment length',
  links: 'Messages that use them are re-pointed automatically', templates: 'Your saved text snippets', workflows: '', notes: 'One request per contact, so slower on big accounts',
  messages: 'Past texts, emails and web chats in each contact\'s thread (slower)' };
async function setHighLevel() {
  clearInterval(HL.timer);
  const d = await api('/ghl/imports');
  const running = d.imports.find((j) => j.status === 'running');
  if (running) return hlShowJob(running.id);
  const past = d.imports.map((j) => `<tr><td>${esc(j.location_name || j.location_id)}</td><td>${pill(j.status)}</td><td>${fmtDate(j.created_at)}</td><td class="muted small">${esc(j.user_email)}</td><td style="text-align:right"><button class="btn-sec btn-sm" onclick="hlShowJob('${esc(j.id)}')">View report</button></td></tr>`).join('');
  $('#set-body').innerHTML = `<div class="card" style="max-width:860px"><h3>Switch from HighLevel</h3>
    <p class="muted small" style="margin-bottom:10px">Bring a HighLevel sub-account over in a few minutes: contacts with their tags, custom fields and opt-outs, pipelines and opportunities, calendars, trigger links, text templates, workflows, notes and message history. This only <b>reads</b> from HighLevel. Nothing there is changed, and nothing is sent to your contacts.</p>
    <ol class="steps-list"><li>In HighLevel, open the sub-account and go to <b>Settings → Private Integrations → Create new integration</b>.</li>
    <li>Tick the <b>View</b> permission for: Contacts, Locations, Custom Fields, Tags, Templates, Opportunities, Calendars, Links, Workflows, Conversations, Conversation Messages and Phone Numbers. Anything you leave out is simply skipped.</li>
    <li>Copy the token and paste it below. The <b>Location ID</b> is on <b>Settings → Business Profile</b>.</li></ol>
    <div class="grid2" style="margin-top:14px"><div class="fg"><label>Private Integration token</label><input id="hl-token" type="password" autocomplete="off" placeholder="pit-…"></div>
    <div class="fg"><label>Location ID</label><input id="hl-loc" autocomplete="off" placeholder="e.g. ve9EPM428h8vShlRW1KT" value="${esc(HL.loc)}"></div></div>
    <div class="row"><button id="hl-check" onclick="hlPreview(this)">Check connection</button><span class="muted small">The token is used for this import only. It is never saved.</span></div>
    <p class="hint" style="margin-top:12px">Importing into a client's own account? Switch to that sub-account first (top left), then run this once per HighLevel sub-account.</p></div>
    ${past ? `<div class="card" style="max-width:860px;margin-top:14px"><h3>Past imports</h3><div class="table-wrap hl-tw"><table><thead><tr><th>HighLevel sub-account</th><th>Status</th><th>Started</th><th>By</th><th></th></tr></thead><tbody>${past}</tbody></table></div></div>` : ''}`;
}
async function hlPreview(btn) {
  const token = $('#hl-token').value.trim(), loc = $('#hl-loc').value.trim();
  if (!token || !loc) return toast('Paste the token and the Location ID', 'err');
  btn.disabled = true; btn.textContent = 'Checking…';
  const pv = await act(() => post('/ghl/preview', { token, location_id: loc }));
  btn.disabled = false; btn.textContent = 'Check connection';
  if (!pv) return;
  Object.assign(HL, { token, loc, pv });
  hlChoose();
}
function hlChoose() {
  const pv = HL.pv, sec = pv.sections;
  const rows = pv.order.map((k) => {
    const s = sec[k] || { ok: false };
    let count = s.count == null ? '' : Number(s.count).toLocaleString(), note = HL_NOTES[k] || '';
    if (k === 'pipelines' && s.ok) count = `${s.count} pipeline${s.count === 1 ? '' : 's'}${s.opportunities != null ? ` · ${Number(s.opportunities).toLocaleString()} opportunities` : ''}`;
    if (k === 'workflows' && s.ok) note = !s.count ? '' : s.full_export ? 'Steps are copied over as drafts for you to check (beta)' : 'HighLevel has not switched on step export for this sub-account, so each one comes over as an empty draft: a checklist to rebuild from';
    if (!s.ok) note = `<span style="color:var(--danger)">${esc(s.error || 'Not available')}</span>`;
    const on = s.ok && k !== 'notes' && k !== 'messages' && (s.count == null || s.count > 0);
    return `<tr><td style="white-space:nowrap"><label class="check"><input type="checkbox" class="hl-sec" value="${k}" ${on ? 'checked' : ''} ${s.ok ? '' : 'disabled'}> <b>${esc(pv.labels[k])}</b></label></td><td>${esc(count)}</td><td class="muted small">${note}</td></tr>`;
  }).join('');
  $('#set-body').innerHTML = `<div class="card" style="max-width:860px"><div class="card-head"><h3>Connected to ${esc(pv.location.name || 'HighLevel')}</h3>${pill('active')}</div>
    <p class="muted small" style="margin-bottom:10px">Pick what to bring over. You can run this again later: anything already imported is matched and skipped, never duplicated.</p>
    <div class="table-wrap hl-tw"><table><thead><tr><th>Bring over</th><th>Found in HighLevel</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>
    <div class="fg" style="max-width:420px;margin-top:14px"><label>If a contact is already here (same phone or email)</label><select id="hl-dup"><option value="update">Update it with HighLevel's details</option><option value="skip">Leave it as it is</option></select></div>
    <p class="hint">Imported contacts are not added to any workflow and get no messages. Anyone marked Do Not Disturb in HighLevel stays opted out here. Workflows always arrive as drafts.</p>
    <div class="row" style="margin-top:12px"><button onclick="hlStart(this)">Start import</button><button class="btn-sec" onclick="setHighLevel()">Back</button></div></div>
    ${hlPhoneCard(pv.phone, pv.location_id)}`;
}
async function hlStart(btn) {
  const sections = $$('.hl-sec:checked').map((x) => x.value);
  if (!sections.length) return toast('Pick at least one thing to import', 'err');
  btn.disabled = true;
  const r = await act(() => post('/ghl/import', { token: HL.token, location_id: HL.loc, sections, duplicate_mode: $('#hl-dup').value, location_name: HL.pv.location.name }));
  btn.disabled = false;
  if (!r) return;
  HL.token = '';
  hlShowJob(r.id);
}
async function hlShowJob(id) {
  clearInterval(HL.timer);
  const draw = async () => {
    if (!$('#set-body') || !location.hash.startsWith('#/settings/highlevel')) return clearInterval(HL.timer);
    let d;
    try { d = await api(`/ghl/imports/${id}`); } catch (e) { clearInterval(HL.timer); return; }
    const j = d.import;
    if (j.status !== 'running') clearInterval(HL.timer);
    hlRenderJob(j, d.labels);
  };
  await draw();
  HL.timer = setInterval(draw, 1500);
  S.timers.push(HL.timer);
}
function hlRenderJob(j, labels) {
  const done = j.status !== 'running', rp = j.report || {};
  const rows = (j.options.sections || []).map((k) => {
    const p = j.progress[k] || {}, st = p.status || 'pending';
    const pct = st === 'done' ? 100 : p.total ? Math.min(100, Math.round(100 * (p.done || 0) / p.total)) : st === 'running' ? 8 : 0;
    const bits = [];
    if (p.created) bits.push(`${Number(p.created).toLocaleString()} added`);
    if (p.updated) bits.push(k === 'profile' ? `${p.updated} blank detail${p.updated === 1 ? '' : 's'} filled in` : `${Number(p.updated).toLocaleString()} updated`);
    if (p.skipped) bits.push(`${Number(p.skipped).toLocaleString()} already here or skipped`);
    if (k === 'workflows' && st === 'done') { bits.length = 0; bits.push(`${p.converted || 0} copied with steps`, `${p.rebuild || 0} to rebuild`); if (p.skipped) bits.push(`${p.skipped} already here`); }
    if (st === 'running' && p.total) bits.unshift(`${Number(p.done || 0).toLocaleString()} of ${Number(p.total).toLocaleString()}`);
    return `<tr><td><b>${esc(labels[k])}</b></td><td style="width:110px">${pill(st === 'pending' ? 'draft' : st).replace('>draft<', '>waiting<')}</td><td style="width:160px"><div class="progress"><div style="width:${pct}%"></div></div></td>
      <td class="small ${st === 'error' ? '' : 'muted'}" ${st === 'error' ? 'style="color:var(--danger)"' : ''}>${esc(st === 'error' ? p.error : bits.join(' · '))}</td></tr>`;
  }).join('');
  const wf = (rp.workflows || []).filter((w) => w.result !== 'exists');
  const wfHtml = wf.length ? `<div class="card" style="max-width:860px;margin-top:14px"><h3>Workflows</h3>
    <p class="muted small" style="margin-bottom:8px">Every workflow arrives as a <b>draft</b>, so nothing fires until you have checked it and pressed Publish.${wf.some((w) => w.result === 'rebuild') ? ' HighLevel only lets some sub-accounts export workflow steps. The ones marked "Rebuild" came over as an empty draft with the same name: open it, add the steps, publish.' : ''}</p>
    <div class="table-wrap hl-tw"><table><thead><tr><th>Workflow</th><th>In HighLevel</th><th>Result</th><th></th></tr></thead><tbody>${wf.map((w) => `<tr><td><b>${esc(w.name)}</b>${(w.notes || []).length ? `<ul class="small muted" style="margin:4px 0 0 16px">${w.notes.map((n) => `<li>${esc(n)}</li>`).join('')}</ul>` : ''}</td><td>${esc(w.ghl_status || '')}</td>
      <td>${w.result === 'converted' ? `<span class="pill st-done">${w.steps} step${w.steps === 1 ? '' : 's'} copied</span>` : '<span class="pill st-paused">Rebuild</span>'}</td>
      <td style="text-align:right">${w.id ? `<button class="btn-sec btn-sm" onclick="openWorkflow('${esc(w.id)}')">Open</button>` : ''}</td></tr>`).join('')}</tbody></table></div></div>` : '';
  const warn = (rp.warnings || []).length ? `<div class="card" style="max-width:860px;margin-top:14px"><h3>Worth a look</h3><ul class="steps-list">${rp.warnings.map((w) => `<li>${esc(w)}</li>`).join('')}</ul></div>` : '';
  const links = (rp.links || []).length ? `<p class="hint" style="margin-top:10px">Trigger links got new merge fields here: ${rp.links.map((l) => `<span class="mono">${esc(l.token)}</span>`).join(', ')}. Imported templates and workflows already use them.</p>` : '';
  const next = done && j.status === 'completed' ? `<div class="card" style="max-width:860px;margin-top:14px"><h3>Finish the switch</h3><ol class="steps-list">
    <li><b>Texting:</b> connect a number in <a href="#/settings/phone">Phone &amp; SMS</a>. See the phone number plan below.</li>
    <li><b>Email:</b> connect your Gmail or other mailbox in <a href="#/settings/email">Email</a>.</li>
    <li><b>Workflows:</b> open each draft in <a href="#/workflows">Workflows</a>, check it, then publish.</li>
    <li><b>Forms and websites:</b> point your forms at this account (<a href="#/forms">Forms</a>) or rebuild pages in <a href="#/sites">Sites &amp; Funnels</a>.</li>
    <li><b>Calendars:</b> set your hours in <a href="#/calendars">Calendars</a> and share the new booking links.</li></ol></div>` : '';
  $('#set-body').innerHTML = `<div class="card" style="max-width:860px"><div class="card-head"><h3>Import from HighLevel${j.location_name ? `: ${esc(j.location_name)}` : ''}</h3>${pill(j.status)}</div>
    <p class="muted small" style="margin-bottom:10px">${done ? (j.status === 'completed' ? `Finished ${fmtDate(j.finished_at)}. <a href="#/contacts">See your contacts</a>.` : esc(j.error || 'The import stopped.') + ' You can run it again: nothing gets duplicated.') : 'Working… you can leave this page; the import keeps running.'}</p>
    <div class="table-wrap hl-tw"><table><tbody>${rows}</tbody></table></div>${links}
    ${done ? '<div class="row" style="margin-top:12px"><button class="btn-sec" onclick="setHighLevel()">Import another sub-account</button></div>' : ''}</div>
    ${done ? wfHtml + warn + next + hlPhoneCard(rp.phone, j.location_id) : ''}`;
}
function hlPhoneCard(ph, locId) {
  if (!ph) return '';
  const nums = ph.numbers || [];
  if (!nums.length) return `<div class="card" style="max-width:860px;margin-top:14px"><h3>Phone numbers</h3><p class="muted small">${ph.error ? `We could not read the phone numbers (${esc(ph.error)}). ` : 'No phone numbers were found in this sub-account. '}You can connect or buy a number any time in <a href="#/settings/phone">Phone &amp; SMS</a>.</p></div>`;
  const list = nums.map((n) => `<span class="tag" style="background:var(--hover);color:var(--text);font-size:12px;padding:4px 10px">${esc(fmtPhone(n.phone))}${n.name && n.name !== n.phone ? ` · ${esc(n.name)}` : ''}${n.default ? ' · default' : ''}</span>`).join(' ');
  if (ph.lc === false) {
    return `<div class="card" style="max-width:860px;margin-top:14px"><h3>Phone numbers: nothing to re-verify</h3><div style="margin-bottom:8px">${list}</div>
      <p class="muted small">These numbers live in your own Twilio account, not in HighLevel. Paste the same Twilio Account SID and Auth Token into <a href="#/settings/phone">Phone &amp; SMS</a> and they work here straight away. Your A2P 10DLC registration stays exactly as it is.</p></div>`;
  }
  const req = `Hello,\n\nPlease migrate the phone number(s) below from LC Phone to my own Twilio account.\n\nHighLevel Location ID: ${locId}\nDestination Twilio Account SID: AC________________________________\nNumber(s):\n${nums.map((n) => '  ' + n.phone).join('\n')}\nPreferred cutover window: any weekday, 9am-5pm\n\nPlease do not release or disable the number(s) before the cutover. Thank you.`;
  return `<div class="card" style="max-width:860px;margin-top:14px"><h3>Phone numbers: keep them, no new numbers needed</h3><div style="margin-bottom:8px">${list}</div>
    <p class="muted small" style="margin-bottom:8px">These are LeadConnector (LC Phone) numbers. You keep them: HighLevel Support moves them into a Twilio account that you own, usually within 1 to 2 business days.</p>
    <ol class="steps-list"><li>Create a free <a href="https://www.twilio.com/try-twilio" target="_blank" rel="noopener">Twilio account</a> and copy its <b>Account SID</b> (starts with AC).</li>
    <li>Send this request to HighLevel Support (the ? button inside HighLevel), with your SID filled in:</li></ol>
    <textarea id="hl-req" class="mono" rows="9" style="margin:8px 0;font-size:12px">${esc(req)}</textarea>
    <div class="row"><button class="btn-sec btn-sm" onclick="navigator.clipboard.writeText($('#hl-req').value).then(()=>toast('Copied'))">${ic('copy')}Copy request</button></div>
    <ol class="steps-list" start="3"><li>In Twilio, register your business for texting (<b>A2P 10DLC</b>: brand, then campaign). The carriers tie this registration to the account, not the number, so it has to be done once in your Twilio account. Approval can take from a few days to a few weeks.</li>
    <li>Paste the Twilio SID, token and number into <a href="#/settings/phone">Phone &amp; SMS</a>.</li></ol>
    <p class="hint" style="margin-top:10px">To avoid downtime, keep texting from HighLevel until Twilio approves the registration, then ask Support for the cutover. Don't cancel HighLevel or release the numbers before the move is confirmed.</p></div>`;
}
async function setIntegrations() {
  const d = await api('/integrations'); const gg = d.google;
  const conns = gg.connections.map((c) => `<div class="timeline-item"><div class="tl-ico">${ic('google')}</div><div class="grow"><b>${esc(c.google_email || 'Google account')}</b> ${c.status === 'active' ? pill('active') : pill('error')}${c.error ? `<div class="small" style="color:var(--danger)">${esc(c.error)}</div>` : ''}<div class="muted small">Connected ${fmtDate(c.created_at)}</div></div>
    ${c.status !== 'active' ? `<a class="btn btn-sm" href="/api/integrations/google/connect">Reconnect</a>` : ''}<button class="btn-sec btn-sm" onclick="googleDisconnect(${c.id})">Disconnect</button></div>`).join('');
  let setup = '';
  if (!gg.configured) {
    setup = gg.can_configure ? `<div class="card" style="background:var(--card2);margin-top:14px"><h3>One-time setup (admin)</h3>
      <p class="muted small" style="margin-bottom:8px">Google needs an OAuth app for your install. Create it once in Google Cloud and every sub-account can connect its own calendar.</p>
      <ol class="steps-list"><li>Go to <a href="https://console.cloud.google.com/apis/library/calendar-json.googleapis.com" target="_blank">Google Cloud → Google Calendar API</a> and click <b>Enable</b>.</li>
      <li>Open <a href="https://console.cloud.google.com/auth/overview" target="_blank">Google Auth Platform</a>, set the app name, choose <b>External</b>, and on <b>Audience</b> click <b>Publish app</b>.</li>
      <li>Under <b>Clients</b> create an <b>OAuth client ID</b> → type <b>Web application</b>, and add this <b>Authorized redirect URI</b>:</li></ol>
      <div class="code-box" style="margin:8px 0">${esc(gg.redirect_uri)}</div>
      <div class="grid2"><div class="fg"><label>Client ID</label><input id="gc-id" placeholder="1234-abc.apps.googleusercontent.com" value="${esc(gg.client_id)}"></div><div class="fg"><label>Client secret</label><input id="gc-sec" type="password" placeholder="GOCSPX-…"></div></div>
      <button onclick="saveGoogleConfig(this)">Save Google credentials</button></div>`
      : '<p class="muted small" style="margin-top:12px">Google Calendar hasn\'t been set up on this install yet. Ask your agency admin to add the Google credentials in Settings → Integrations.</p>';
  }
  $('#set-body').innerHTML = `<div class="card" style="max-width:820px"><div class="int-card"><div class="int-logo">${ic('google')}</div><div class="grow">
    <div class="card-head" style="margin-bottom:4px"><h3>Google Calendar</h3>${gg.connections.length ? pill('active') : gg.configured ? '<span class="pill st-draft">Not connected</span>' : '<span class="pill st-paused">Setup needed</span>'}</div>
    <p class="muted small">Two-way sync: busy times on your Google Calendar block those slots on your booking pages, and every booking, reschedule and cancellation is written to Google automatically.</p>
    ${gg.configured ? `<div style="margin-top:12px">${conns || ''}<div class="row" style="margin-top:10px"><a class="btn ${gg.connections.length ? 'btn-sec' : ''}" href="/api/integrations/google/connect">${ic('google')}${gg.connections.length ? 'Connect another Google account' : 'Connect Google Calendar'}</a></div>
      ${gg.connections.length ? `<p class="hint" style="margin-top:10px">Next: open <a href="#/calendars">Calendars</a> → Edit a calendar → <b>Google Calendar sync</b> and pick which Google calendar to use.</p>` : ''}
      ${gg.can_configure && !gg.from_env ? `<details style="margin-top:12px"><summary class="small muted" style="cursor:pointer">Admin: Google OAuth credentials</summary><div class="grid2" style="margin-top:8px"><div class="fg"><label>Client ID</label><input id="gc-id" value="${esc(gg.client_id)}"></div><div class="fg"><label>Client secret</label><input id="gc-sec" type="password" placeholder="(saved — leave blank to keep)"></div></div><div class="hint">Redirect URI: <span class="mono">${esc(gg.redirect_uri)}</span></div><button class="btn-sec btn-sm" style="margin-top:8px" onclick="saveGoogleConfig(this)">Update</button></details>` : ''}</div>` : setup}
  </div></div></div>`;
}
async function saveGoogleConfig(btn) {
  btn.disabled = true;
  const r = await act(() => api('/integrations/google/config', { method: 'PUT', body: { client_id: $('#gc-id').value.trim(), client_secret: $('#gc-sec').value.trim() } }), 'Google credentials saved');
  btn.disabled = false;
  if (r) setIntegrations();
}
async function googleDisconnect(id) { if (confirm('Disconnect this Google account? Calendars using it will stop syncing.') && await act(() => del(`/integrations/google/${id}`), 'Disconnected')) setIntegrations(); }
function setBusiness(s) {
  $('#set-body').innerHTML = `<div class="card" style="max-width:760px"><h3>Business profile</h3><p class="muted small" style="margin-bottom:12px">Used in variables like {{location.name}} and as the reply-to address for emails.</p>
  <div class="grid2"><div class="fg"><label>Business name</label><input id="sb-name" value="${esc(s.name)}"></div><div class="fg"><label>Business email</label><input id="sb-email" type="email" value="${esc(s.business_email)}"></div></div>
  <div class="grid2"><div class="fg"><label>Business phone</label><input id="sb-phone" value="${esc(s.business_phone)}" placeholder="Defaults to your SMS number"></div><div class="fg"><label>Website</label><input id="sb-web" value="${esc(s.business_website)}"></div></div>
  <div class="fg"><label>Address</label><input id="sb-addr" value="${esc(s.business_address)}"></div>
  <div class="fg"><label>Timezone (used for {{right_now.*}} and task due dates)</label><select id="sb-tz">${[...new Set([s.timezone, ...TZS])].map((t) => `<option ${t === s.timezone ? 'selected' : ''}>${esc(t)}</option>`).join('')}</select></div>
  <button onclick="saveSettings({name:$('#sb-name').value,business_email:$('#sb-email').value,business_phone:$('#sb-phone').value,business_website:$('#sb-web').value,business_address:$('#sb-addr').value,timezone:$('#sb-tz').value})">Save</button></div>`;
}
const SMS_PROVIDERS = [['twilio', 'Twilio', 'sms'], ['sendivo', 'Sendivo', 'send'], ['webhook', 'Custom webhook', 'link']];
async function saveMissedCall() {
  const r = await saveSettings({ missed_call_enabled: $('#mc-on').checked ? 1 : 0, missed_call_forward: $('#mc-fwd').value.trim(), missed_call_message: $('#mc-msg').value }, 'Missed-call text back saved');
  if (r !== undefined && $('#mc-on').checked && $('#mc-on').dataset.connected !== '1') toast('Now click "Connect my Twilio number" so calls reach KoldEmail');
}
async function connectVoice() { const r = await act(() => post('/settings/missed-call/connect'), 'Twilio number connected — missed calls will be texted back'); if (r) $('#mc-on').dataset.connected = '1'; }
function setPhone(s) {
  const active = s.sms_provider || '';
  const pick = SP.view || s.sms_provider_choice || active || 'twilio';
  SP.view = pick;
  const configured = { twilio: !!(s.twilio_sid && s.twilio_token_set && s.twilio_phone), sendivo: !!s.sendivo_key_set, webhook: !!s.sms_webhook_url };
  const card = ([k, l, icon]) => `<button class="sms-prov ${pick === k ? 'on' : ''}" onclick="SP.view='${k}';setPhone(S.settings)"><span class="tl-ico">${ic(icon)}</span><span class="grow" style="text-align:left"><b>${l}</b><span class="small muted" style="display:block">${active === k ? 'Sending texts' : configured[k] ? 'Configured' : 'Not set up'}</span></span>${active === k ? ic('check') : ''}</button>`;
  let body = '';
  if (pick === 'twilio') body = `<div class="grid2"><div class="fg"><label>Account SID</label><input id="sp-sid" value="${esc(s.twilio_sid)}" placeholder="AC…"></div><div class="fg"><label>Auth token</label><input id="sp-token" type="password" placeholder="${s.twilio_token_set ? esc(s.twilio_token_masked) + ' (saved — leave blank to keep)' : 'Paste auth token'}"></div></div>
    <div class="fg"><label>Twilio phone number</label><input id="sp-phone" value="${esc(s.twilio_phone)}" placeholder="+15551234567"></div>
    <div class="row"><button onclick="savePhone('twilio')">Save & use Twilio</button></div>
    <div class="section-title">Receive replies</div><p class="small muted" style="margin-bottom:6px">In Twilio → Phone Numbers → your number → Messaging → "A message comes in", set Webhook (HTTP POST) to:</p><div class="code-box">${esc(s.inbound_sms_webhook)}</div>`;
  if (pick === 'sendivo') body = `<p class="muted small" style="margin-bottom:12px">Send through <a href="https://sendivo.io" target="_blank">Sendivo</a> with your API key. Create one in your Sendivo dashboard (it starts with <span class="mono">sdk_</span>).</p>
    <div class="fg"><label>Sendivo API key</label><div class="row" style="flex-wrap:nowrap"><input id="sp-skey" type="password" class="grow" autocomplete="off" placeholder="${s.sendivo_key_set ? esc(s.sendivo_key_masked) + ' (saved — leave blank to keep)' : 'sdk_…'}"><button class="btn-sec" onclick="sendivoTest(this)">${ic('refresh')}Test connection</button></div><div id="sp-stest" class="hint"></div></div>
    <div class="fg"><label>Send from number</label><div id="sp-sfrom-wrap"><input id="sp-sfrom" value="${esc(s.sendivo_from)}" placeholder="Leave blank to use your Sendivo default number"></div><div class="hint">Click <b>Test connection</b> to pick from the numbers on your Sendivo account.</div></div>
    <details style="margin-bottom:12px"><summary class="small muted" style="cursor:pointer">Advanced</summary><div class="fg" style="margin-top:8px"><label>API base URL</label><input id="sp-sbase" value="${esc(s.sendivo_base)}" placeholder="https://app.sendivo.io/api/v1"></div></details>
    <div class="row"><button onclick="savePhone('sendivo')">Save & use Sendivo</button>${s.sendivo_key_set ? `<button class="btn-sec" onclick="if(confirm('Remove the saved Sendivo key?'))saveSettings({sendivo_key:'__clear__',sms_provider:''},'Sendivo key removed').then(()=>setPhone(S.settings))">Remove key</button>` : ''}</div>
    <div class="section-title">Connect replies & delivery reports</div><p class="small muted" style="margin-bottom:6px">In Sendivo → Settings → API → Webhooks, paste this URL into <b>Inbound Message Received</b> and <b>Outbound Delivery Status</b>, turn them on, and save:</p><div class="row" style="flex-wrap:nowrap"><div class="code-box grow">${esc(s.sendivo_inbound_webhook)}</div><button class="btn-sec btn-sm" onclick="navigator.clipboard.writeText(${esc(JSON.stringify(s.sendivo_inbound_webhook))}).then(()=>toast('Webhook URL copied'))">${ic('copy')}Copy</button></div>
    <div class="hint">This link contains this sub-account's private key — only paste it into Sendivo.</div>
    <div class="fg" style="margin-top:12px"><label>Webhook signing secret (optional, recommended)</label><input id="sp-ssec" type="password" autocomplete="off" placeholder="${s.sendivo_secret_set ? '•••••••• (saved — leave blank to keep)' : 'Paste the signing secret Sendivo shows for your webhook'}"><div class="hint">When set, KoldEmail rejects any webhook that isn't really from Sendivo.</div></div>
    <label class="check" style="margin:6px 0"><input type="checkbox" id="sp-stags" ${s.sendivo_reply_tags !== 0 ? 'checked' : ''}> Tag contacts with Sendivo's reply type (e.g. <span class="mono">positive reply</span>, <span class="mono">question</span>) — use these tags to trigger workflows</label>
    <label class="check" style="margin:6px 0 12px"><input type="checkbox" id="sp-sopt" ${s.sendivo_optout_sync !== 0 ? 'checked' : ''}> Sync opt-outs: when a contact is marked DND here, opt them out in Sendivo too</label>
    <div class="row"><button class="btn-sec" onclick="savePhone('sendivo')">Save Sendivo settings</button></div>
    ${s.sendivo_key_set ? '<div class="section-title">Your Sendivo account</div><div id="sp-sov" class="muted small">Loading…</div>' : ''}`;
  if (pick === 'webhook') body = `<p class="muted small" style="margin-bottom:10px">For any other SMS gateway (Zapier, Make, your own server). We POST <span class="mono">{"to","body"}</span> to your URL.</p>
    <div class="fg"><label>Outbound webhook URL</label><input id="sp-wh" value="${esc(s.sms_webhook_url)}" placeholder="https://…"></div>
    <div class="row"><button onclick="savePhone('webhook')">Save & use webhook</button></div>
    <div class="section-title">Receive replies</div><p class="small muted" style="margin-bottom:6px">POST <span class="mono">{"from","body"}</span> (JSON or form) to:</p><div class="code-box">${esc(s.generic_inbound_webhook)}</div>`;
  $('#set-body').innerHTML = `<div class="card" style="max-width:820px"><div class="card-head"><h3>SMS provider</h3>${active ? `<span class="pill st-completed">Sending with ${esc(SMS_PROVIDERS.find((p) => p[0] === active)?.[1] || active)}</span>` : '<span class="pill st-paused">Not connected</span>'}</div>
    <p class="muted small" style="margin-bottom:12px">Pick who sends this sub-account's texts. Each sub-account can use a different provider.</p>
    <div class="sms-provs">${SMS_PROVIDERS.map(card).join('')}</div>
    <div style="margin-top:16px">${body}</div>
    <div class="section-title">Send a test SMS</div><div class="row"><input id="sp-test" placeholder="Your cell, e.g. 555-123-4567" style="max-width:260px"><button class="btn-sec" onclick="testSms(this)">Send test</button>${active ? `<span class="small muted">sends with ${esc(SMS_PROVIDERS.find((p) => p[0] === active)?.[1] || active)}</span>` : ''}</div></div>
  <div class="card" style="max-width:820px"><h3>📞 Missed-call text back</h3><p class="muted small" style="margin-bottom:10px">When someone calls your Twilio number and nobody answers, they automatically get a text so the lead doesn't go to a competitor. Calls ring your cell first if you add a forwarding number. ${s.twilio_phone ? '' : '<b>Needs a Twilio number</b> (Sendivo numbers are text-only).'}</p>
    <label class="check" style="margin-bottom:10px"><input type="checkbox" id="mc-on" ${s.missed_call_enabled ? 'checked' : ''}> Text back missed calls</label>
    <div class="fg"><label>Ring this phone first (optional)</label><input id="mc-fwd" value="${esc(s.missed_call_forward || '')}" placeholder="Your cell, e.g. (918) 555-0100"><div class="hint">Calls ring here for 20 seconds. If you don't pick up, the caller gets the text. Leave blank to text every caller right away.</div></div>
    <div class="fg"><label>Text message</label>${composer('mc-msg', s.missed_call_message || '', { rows: 2, sms: true })}</div>
    <div class="row" style="gap:8px"><button onclick="saveMissedCall()">Save</button>${s.twilio_phone ? `<button class="btn-sec" onclick="connectVoice()">${ic('plug')}Connect my Twilio number</button>` : ''}</div>
    <div class="hint" style="margin-top:8px">"Connect" points your Twilio number's incoming calls at <span class="mono">${esc(s.voice_webhook)}</span>. Use the <b>Missed Call</b> workflow trigger to follow up automatically.</div></div>
  <div class="card" style="max-width:820px"><h3>Quiet hours</h3><p class="muted small" style="margin-bottom:10px">Campaign and workflow texts only go out inside this window (${esc(s.timezone || 'America/New_York')} time). Anything scheduled outside it waits and sends when the window opens. Your own manual texts and replies always send right away.</p>
    <label class="check" style="margin-bottom:10px"><input type="checkbox" id="qh-on" ${s.quiet_hours_enabled ? 'checked' : ''}> Only send automated texts during these hours</label>
    <div class="row" style="gap:10px;align-items:flex-end"><div class="fg" style="margin:0"><label>From</label><input id="qh-start" type="time" value="${esc(s.quiet_start || '09:00')}"></div><div class="fg" style="margin:0"><label>Until</label><input id="qh-end" type="time" value="${esc(s.quiet_end || '20:00')}"></div>
      <div class="fg" style="margin:0"><label>Days</label><div class="seg">${['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].map((dn, i) => `<button type="button" class="${(s.quiet_days || '0123456').includes(String(i)) ? 'on' : ''}" data-day="${i}" onclick="this.classList.toggle('on')">${dn}</button>`).join('')}</div></div>
      <button onclick="saveSettings({quiet_hours_enabled:$('#qh-on').checked?1:0,quiet_start:$('#qh-start').value,quiet_end:$('#qh-end').value,quiet_days:[...document.querySelectorAll('[data-day].on')].map(b=>b.dataset.day).join('')},'Quiet hours saved')">Save</button></div>
    <div class="hint">Common choice for cold outreach: 9:00 AM – 8:00 PM, Monday – Saturday.</div></div>
  <div class="card" style="max-width:820px"><h3>Default form auto-reply</h3><p class="muted small" style="margin-bottom:10px">Used for forms that don't have their own auto-reply.</p>${composer('sp-ar', s.auto_reply || '', { rows: 2 })}<label class="check" style="margin:10px 0"><input type="checkbox" id="sp-are" ${s.auto_reply_enabled ? 'checked' : ''}> Enabled</label><button onclick="saveSettings({auto_reply:$('#sp-ar').value,auto_reply_enabled:$('#sp-are').checked?1:0})">Save</button></div>`;
  if (pick === 'sendivo' && s.sendivo_key_set) loadSendivoOverview();
}
const SP = { view: '' };
async function loadSendivoOverview() {
  const el = $('#sp-sov'); if (!el) return;
  try {
    const d = await api('/settings/sendivo/overview');
    const m = d.metrics;
    const stat = (l, v) => `<div class="stat-mini"><div class="small muted">${l}</div><b>${v}</b></div>`;
    const good = (st) => /active|approved|verified|registered/i.test(st || '');
    el.classList.remove('muted', 'small');
    el.innerHTML = `${m ? `<div class="small muted" style="margin-bottom:6px">Last 30 days</div><div class="stat-minis">${stat('Texts sent', (m.sms_sent ?? 0).toLocaleString())}${stat('Delivery rate', m.delivery_rate != null ? m.delivery_rate + '%' : '—')}${stat('Reply rate', m.response_rate != null ? m.response_rate + '%' : '—')}${stat('Opt-out rate', m.opt_out_rate != null ? m.opt_out_rate + '%' : '—')}${stat('Replies received', (m.inbound_sms_received ?? 0).toLocaleString())}</div>` : ''}
      <div class="grid2" style="margin-top:12px"><div><div class="small muted" style="margin-bottom:6px">Phone numbers</div>${(d.numbers || []).map((n) => `<div class="row" style="justify-content:space-between;padding:6px 0;border-bottom:1px solid var(--border)"><span><b>${esc(fmtPhone(n.phone))}</b>${n.name ? ` <span class="small muted">${esc(n.name)}</span>` : ''}${n.campaign ? `<div class="small muted">${esc(n.campaign)}</div>` : ''}</span><span class="pill ${good(n.status) ? 'st-completed' : 'st-paused'}">${esc(n.status || 'unknown')}</span></div>`).join('') || '<div class="small muted">No numbers yet</div>'}</div>
      <div><div class="small muted" style="margin-bottom:6px">10DLC campaigns</div>${(d.campaigns || []).map((x) => `<div class="row" style="justify-content:space-between;padding:6px 0;border-bottom:1px solid var(--border)"><span><b>${esc(x.name)}</b><div class="small muted">${esc(x.brand)} · ${x.numbers} number${x.numbers === 1 ? '' : 's'}</div></span><span class="pill ${good(x.status) ? 'st-completed' : 'st-paused'}">${esc(x.status || 'unknown')}</span></div>`).join('') || '<div class="small muted">No campaigns yet</div>'}</div></div>
      ${d.errors ? `<div class="hint" style="color:var(--danger)">${esc(Object.values(d.errors)[0])}</div>` : ''}`;
  } catch (e) { el.innerHTML = `<span style="color:var(--danger)">${esc(e.message)}</span>`; }
}
async function savePhone(kind) {
  let body;
  if (kind === 'twilio') body = { twilio_sid: $('#sp-sid').value, twilio_token: $('#sp-token').value, twilio_phone: $('#sp-phone').value, sms_provider: 'twilio' };
  if (kind === 'sendivo') {
    const key = $('#sp-skey').value.trim();
    if (!key && !S.settings.sendivo_key_set) return toast('Paste your Sendivo API key', 'err');
    body = { sendivo_key: key, sendivo_from: $('#sp-sfrom').value, sendivo_base: $('#sp-sbase').value, sms_provider: 'sendivo',
      sendivo_webhook_secret: $('#sp-ssec').value.trim(), sendivo_reply_tags: $('#sp-stags').checked ? 1 : 0, sendivo_optout_sync: $('#sp-sopt').checked ? 1 : 0 };
  }
  if (kind === 'webhook') { if (!$('#sp-wh').value.trim()) return toast('Enter the webhook URL', 'err'); body = { sms_webhook_url: $('#sp-wh').value, sms_provider: 'webhook' }; }
  const r = await saveSettings(body, 'SMS provider saved');
  if (r) { SP.view = kind; setPhone(S.settings); }
}
async function sendivoTest(btn) {
  btn.disabled = true; $('#sp-stest').textContent = 'Checking…';
  try {
    const d = await post('/settings/sendivo/test', { key: $('#sp-skey').value.trim(), base: $('#sp-sbase').value.trim() });
    const cur = $('#sp-sfrom').value;
    $('#sp-stest').innerHTML = `<span style="color:var(--ok)">✓ Key works.</span> ${d.numbers.length ? `${d.numbers.length} number${d.numbers.length === 1 ? '' : 's'} found.` : 'No phone numbers on this Sendivo account yet — Sendivo will use your default.'}`;
    if (d.numbers.length) $('#sp-sfrom-wrap').innerHTML = `<select id="sp-sfrom"><option value="">Sendivo default number</option>${d.numbers.map((n) => `<option value="${esc(n.phone)}" ${n.phone === cur ? 'selected' : ''}>${esc(fmtPhone(n.phone))}${n.label ? ' — ' + esc(n.label) : ''}${n.active ? '' : ' (inactive)'}</option>`).join('')}</select>`;
  } catch (e) { $('#sp-stest').innerHTML = `<span style="color:var(--danger)">${esc(e.message)}</span>`; }
  btn.disabled = false;
}
async function testSms(btn) { btn.disabled = true; await act(() => post('/settings/test-sms', { to: $('#sp-test').value }), 'Test message sent'); btn.disabled = false; }
const EMAIL_PRESETS = {
  gmail: { label: 'Gmail', host: 'smtp.gmail.com', port: 587, sec: 'starttls', imap: 'imap.gmail.com', limit: 450, appPw: 'https://myaccount.google.com/apppasswords',
    help: 'Gmail needs an <b>App Password</b> (not your normal password). Turn on 2-Step Verification, then create one at <a href="https://myaccount.google.com/apppasswords" target="_blank">myaccount.google.com/apppasswords</a> and paste the 16-letter code below. Gmail allows about 500 emails a day.' },
  workspace: { label: 'Google Workspace', host: 'smtp.gmail.com', port: 587, sec: 'starttls', imap: 'imap.gmail.com', limit: 1800, appPw: 'https://myaccount.google.com/apppasswords',
    help: 'Use your work email and an <b>App Password</b> from <a href="https://myaccount.google.com/apppasswords" target="_blank">myaccount.google.com/apppasswords</a> (needs 2-Step Verification; your admin must allow it). Workspace allows about 2,000 emails a day.' },
  outlook: { label: 'Outlook / Microsoft 365', host: 'smtp.office365.com', port: 587, sec: 'starttls', imap: 'outlook.office365.com', limit: 2000,
    help: 'Microsoft 365 admins must turn on <b>Authenticated SMTP</b> for the mailbox. Accounts with 2-step sign-in need an App Password. Some Microsoft tenants block password logins entirely — if the test fails, use SMTP from your domain host or Mailgun instead.' },
  yahoo: { label: 'Yahoo', host: 'smtp.mail.yahoo.com', port: 465, sec: 'ssl', imap: 'imap.mail.yahoo.com', limit: 450,
    help: 'Yahoo needs an <b>App Password</b>: Account Security → Generate app password.' },
  zoho: { label: 'Zoho Mail', host: 'smtp.zoho.com', port: 465, sec: 'ssl', imap: 'imap.zoho.com', limit: 450,
    help: 'Use your Zoho email and password (or an app-specific password if 2FA is on). IMAP must be enabled in Zoho Mail settings.' },
  mailgun: { label: 'Mailgun', host: 'smtp.mailgun.org', port: 587, sec: 'starttls', imap: '', limit: 0,
    help: 'In Mailgun → Sending → Domain settings → SMTP credentials, use the login (e.g. postmaster@mg.yourdomain.com) and its password. Best for big campaigns. Mailgun doesn\'t receive replies — set your From address to a real inbox you read.' },
  sendgrid: { label: 'SendGrid', host: 'smtp.sendgrid.net', port: 587, sec: 'starttls', imap: '', user: 'apikey', limit: 0,
    help: 'Username is literally <span class="mono">apikey</span>; the password is a SendGrid API key with Mail Send permission. Your From address must be a verified sender in SendGrid.' },
  custom: { label: 'Other SMTP server', host: '', port: 587, sec: 'starttls', imap: '', limit: 0,
    help: 'Use the SMTP details from your email host (cPanel, GoDaddy, Namecheap, Fastmail, Amazon SES, etc.). Port 587 uses STARTTLS; 465 uses SSL.' },
};
const EM = { preset: '' };
function setEmail(s) {
  const own = s.email_provider === 'smtp';
  const pk = EM.preset || s.email_preset || (own ? 'custom' : 'gmail');
  EM.preset = pk;
  const p = EMAIL_PRESETS[pk];
  const sameP = pk === s.email_preset;
  const v = (k, def) => (sameP || pk === 'custom') && s[k] ? s[k] : def;
  const st = s.imap_status || '';
  const stHtml = !st ? '' : st.startsWith('ok') ? `<span style="color:var(--ok)">✓ Connected</span> <span class="muted">· last checked ${esc(fmtDate(st.split(' · ')[1] || ''))}</span>` : `<span style="color:var(--danger)">${esc(st.replace(/^error: /, '').split(' · ')[0])}</span>`;
  $('#set-body').innerHTML = `<div class="card" style="max-width:820px"><div class="card-head"><h3>Email sending</h3>${own ? `<span class="pill st-completed" style="text-transform:none">Sending as ${esc(s.email_from_address)}</span>` : '<span class="pill st-paused">Using KoldEmail default</span>'}</div>
    <p class="muted small" style="margin-bottom:12px">Connect this sub-account's own mailbox or SMTP server so emails come from <b>your</b> address, and replies come back into Conversations. Until you connect one, emails go out from <span class="mono">${esc(s.system_email_from)}</span>.</p>
    <div class="em-presets">${Object.entries(EMAIL_PRESETS).map(([k, x]) => `<button class="sms-prov ${pk === k ? 'on' : ''}" onclick="EM.preset='${k}';setEmail(S.settings)"><span class="grow" style="text-align:left"><b>${x.label}</b>${s.email_preset === k && own ? '<span class="small muted" style="display:block">Connected</span>' : ''}</span></button>`).join('')}</div>
    <div class="hint-box" style="margin:14px 0">${p.help}</div>
    <div class="grid2"><div class="fg"><label>From name</label><input id="em-fname" value="${esc(s.email_from_name || '')}" placeholder="${esc(s.name || 'Your business')}"></div>
      <div class="fg"><label>From email</label><input id="em-from" type="email" value="${esc(s.email_from_address || '')}" placeholder="you@yourdomain.com" oninput="const u=$('#em-user');if(u&&!u.dataset.touched&&!'${p.user || ''}')u.value=this.value"></div></div>
    <div class="grid2"><div class="fg"><label>Username</label><input id="em-user" value="${esc(p.user || v('smtp_user', s.email_from_address || ''))}" oninput="this.dataset.touched=1" placeholder="Usually your full email address"></div>
      <div class="fg"><label>${p.appPw ? 'App Password' : 'Password'}</label><input id="em-pass" type="password" autocomplete="new-password" placeholder="${s.smtp_pass_set && own ? '•••••••• (saved — leave blank to keep)' : p.appPw ? '16-letter app password' : 'Password or API key'}"></div></div>
    <details ${pk === 'custom' ? 'open' : ''} style="margin-bottom:12px"><summary class="small muted" style="cursor:pointer">Server settings ${pk === 'custom' ? '' : '(filled in for ' + p.label + ')'}</summary>
      <div class="grid-srv" style="margin-top:8px"><div class="fg"><label>SMTP server</label><input id="em-host" value="${esc(v('smtp_host', p.host))}" placeholder="smtp.yourhost.com"></div>
      <div class="fg"><label>Port</label><input id="em-port" type="number" value="${esc(v('smtp_port', p.port))}"></div>
      <div class="fg"><label>Security</label><select id="em-sec">${[['starttls', 'STARTTLS (587)'], ['ssl', 'SSL/TLS (465)'], ['none', 'None']].map(([k, l]) => `<option value="${k}" ${v('smtp_security', p.sec) === k ? 'selected' : ''}>${l}</option>`).join('')}</select></div></div>
      <div class="fg"><label>Daily sending limit</label><input id="em-limit" type="number" min="0" value="${esc(v('email_daily_limit', p.limit))}" style="max-width:160px"><div class="hint">0 = no limit. When a campaign hits the limit it pauses and continues tomorrow, which protects your mailbox from being suspended.</div></div></details>
    <label class="check" style="margin:0 0 12px"><input type="checkbox" ${s.track_email_clicks !== 0 ? 'checked' : ''} onchange="saveSettings({track_email_clicks:this.checked?1:0},this.checked?'Link click tracking on':'Link click tracking off')"> Track link clicks in emails (links are routed through app.koldemail.com so clicks show on contacts and campaigns)</label>
    <div class="section-title">Replies</div>
    <label class="check" style="margin-bottom:8px"><input type="checkbox" id="em-imap" ${s.imap_enabled && sameP ? 'checked' : (!sameP && p.imap ? 'checked' : '')} onchange="$('#em-imap-box').style.display=this.checked?'':'none'"> Check this inbox for replies (IMAP) — replies from contacts show up in their conversation and trigger "Customer Replied" workflows; bounced emails unsubscribe the contact</label>
    <div id="em-imap-box" style="${(s.imap_enabled && sameP) || (!sameP && p.imap) ? '' : 'display:none'}"><div class="grid-srv"><div class="fg"><label>IMAP server</label><input id="em-ihost" value="${esc(v('imap_host', p.imap))}" placeholder="imap.yourhost.com"></div><div class="fg"><label>Port</label><input id="em-iport" type="number" value="${esc(v('imap_port', 993))}"></div><div class="fg"><label>Status</label><div style="padding-top:8px" class="small">${stHtml || '<span class="muted">Not checked yet</span>'}</div></div></div>
      <details class="small muted" style="margin-bottom:10px"><summary style="cursor:pointer">Different login for the inbox?</summary><div class="grid2" style="margin-top:8px"><div class="fg"><label>IMAP username</label><input id="em-iuser" value="${esc(s.imap_user || '')}" placeholder="Same as above"></div><div class="fg"><label>IMAP password</label><input id="em-ipass" type="password" autocomplete="new-password" placeholder="${s.imap_pass_set ? '•••••••• (saved)' : 'Same as above'}"></div></div></details></div>
    <div class="row" style="margin-top:6px"><button onclick="saveEmail()">Save & connect</button>${own ? `<button class="btn-sec" onclick="if(confirm('Disconnect this email account? Emails will go out from the KoldEmail default address.'))saveSettings({email_provider:'',imap_enabled:0},'Email disconnected').then(()=>{EM.preset='';setEmail(S.settings)})">Disconnect</button>` : ''}</div>
    <div id="em-result" class="hint" style="margin-top:8px"></div>
    ${own ? `<div class="section-title">Test it</div><div class="row"><input id="em-test" type="email" value="${esc(S.me?.user?.email || '')}" placeholder="Send a test email to…" style="max-width:280px"><button class="btn-sec" onclick="testEmail(this)">Send test email</button>${s.imap_enabled ? '<button class="btn-sec" onclick="checkReplies(this)">Check for replies now</button>' : ''}</div><div id="em-test-result" class="hint"></div>` : ''}
  </div>`;
}
async function saveEmail() {
  const from = $('#em-from').value.trim();
  if (!from) return toast('Enter the email address you send from', 'err');
  const pw = $('#em-pass').value.trim();
  const own = S.settings.email_provider === 'smtp';
  if (!pw && !(own && S.settings.smtp_pass_set)) return toast('Enter the password' + (EMAIL_PRESETS[EM.preset].appPw ? ' (App Password)' : ''), 'err');
  const imap = $('#em-imap').checked;
  const body = { email_provider: 'smtp', email_preset: EM.preset, email_from_name: $('#em-fname').value, email_from_address: from, smtp_user: $('#em-user').value.trim() || from,
    smtp_pass: pw, smtp_host: $('#em-host').value.trim(), smtp_port: $('#em-port').value, smtp_security: $('#em-sec').value, email_daily_limit: $('#em-limit').value || 0,
    imap_enabled: imap ? 1 : 0, imap_host: imap ? $('#em-ihost').value.trim() : S.settings.imap_host, imap_port: $('#em-iport').value || 993, imap_user: $('#em-iuser').value.trim(), imap_pass: $('#em-ipass').value.trim() };
  if (!body.smtp_host) return toast('Enter the SMTP server', 'err');
  if (imap && !body.imap_host) return toast('Enter the IMAP server or turn off reply checking', 'err');
  const r = await saveSettings(body, 'Email settings saved — testing connection…');
  if (!r) return;
  setEmail(S.settings);
  $('#em-result').textContent = 'Testing the connection…';
  try {
    const t = await post('/settings/email/test', {});
    const line = (l, x) => x == null ? '' : x === 'ok' ? `<div style="color:var(--ok)">✓ ${l} works</div>` : `<div style="color:var(--danger)">✗ ${l}: ${esc(x)}</div>`;
    $('#em-result').innerHTML = line('Sending (SMTP)', t.smtp) + line('Reply checking (IMAP)', t.imap);
  } catch (e) { $('#em-result').innerHTML = `<span style="color:var(--danger)">${esc(e.message)}</span>`; }
}
async function testEmail(btn) {
  btn.disabled = true; $('#em-test-result').textContent = 'Sending…';
  try { const t = await post('/settings/email/test', { to: $('#em-test').value.trim() }); $('#em-test-result').innerHTML = t.smtp === 'ok' ? `<span style="color:var(--ok)">✓ Sent — check ${esc($('#em-test').value)} (and the spam folder).</span>` : `<span style="color:var(--danger)">${esc(t.smtp)}</span>`; }
  catch (e) { $('#em-test-result').innerHTML = `<span style="color:var(--danger)">${esc(e.message)}</span>`; }
  btn.disabled = false;
}
async function checkReplies(btn) {
  btn.disabled = true; $('#em-test-result').textContent = 'Checking the inbox…';
  try { const r = await post('/settings/email/check-replies', {}); S.settings = await api('/settings');
    $('#em-test-result').innerHTML = r.ok ? `<span style="color:var(--ok)">✓ Inbox connected.</span> ${r.started ? 'Watching for new replies from now on.' : `${r.imported} new repl${r.imported === 1 ? 'y' : 'ies'} from contacts${r.bounces ? `, ${r.bounces} bounce${r.bounces === 1 ? '' : 's'}` : ''}.`}` : `<span style="color:var(--danger)">${esc(r.error)}</span>`; }
  catch (e) { $('#em-test-result').innerHTML = `<span style="color:var(--danger)">${esc(e.message)}</span>`; }
  btn.disabled = false;
}
function setAI(s) {
  $('#set-body').innerHTML = `<div class="card" style="max-width:760px"><h3>AI auto-reply</h3><p class="muted small" style="margin-bottom:12px">When enabled, inbound texts get an automatic AI reply (not for STOP/START or DND contacts). You can also use the "AI reply" workflow step instead.</p>
  <div class="grid2"><div class="fg"><label>Provider</label><select id="ai-prov"><option value="openai" ${s.ai_provider === 'openai' ? 'selected' : ''}>OpenAI</option><option value="anthropic" ${s.ai_provider === 'anthropic' ? 'selected' : ''}>Anthropic</option></select></div><div class="fg"><label>Model</label><input id="ai-model" value="${esc(s.ai_model)}" placeholder="gpt-4o-mini / claude-3-5-haiku-latest"></div></div>
  <div class="fg"><label>API key</label><input id="ai-key" type="password" placeholder="${s.ai_key_set ? esc(s.ai_key_masked) + ' (saved — leave blank to keep)' : 'sk-…'}"></div>
  <div class="fg"><label>Instructions (system prompt)</label><textarea id="ai-prompt" rows="5" placeholder="You are the friendly assistant for ${esc(s.name)}. Answer questions about our services, and try to book a call…">${esc(s.ai_prompt)}</textarea></div>
  <label class="check" style="margin-bottom:12px"><input type="checkbox" id="ai-on" ${s.ai_enabled ? 'checked' : ''}> Auto-reply to every inbound SMS</label>
  <button onclick="saveSettings({ai_provider:$('#ai-prov').value,ai_model:$('#ai-model').value,ai_key:$('#ai-key').value,ai_prompt:$('#ai-prompt').value,ai_enabled:$('#ai-on').checked?1:0},'AI settings saved').then(()=>setAI(S.settings))">Save</button></div>`;
}
async function setFields() {
  await refreshFields();
  $('#set-body').innerHTML = `<div class="card"><div class="card-head"><h3>Custom fields</h3><button onclick="cfModal()">+ Add field</button></div><p class="muted small" style="margin-bottom:12px">Custom fields show on every contact, can be filtered on, imported from CSV, and used in messages as variables.</p>
  <div class="table-wrap"><table><thead><tr><th>Label</th><th>Type</th><th>Variable</th><th>Options</th><th></th></tr></thead><tbody>${S.cfDefs.map((d) => `<tr><td><b>${esc(d.label)}</b></td><td>${esc(d.field_type)}</td><td class="mono small">{{contact.${esc(d.field_key)}}}</td><td class="small">${esc((d.options || []).join(', '))}</td><td><div class="row" style="gap:4px;flex-wrap:nowrap"><button class="btn-sec btn-sm" onclick="cfModal(${d.id})">Edit</button><button class="icon-btn" onclick="cfDelete(${d.id})">${ic('trash')}</button></div></td></tr>`).join('') || '<tr><td colspan="5" class="empty">No custom fields yet</td></tr>'}</tbody></table></div></div>
  <div class="card"><h3>Standard fields</h3><p class="muted small">${S.fields.filter((f) => f.group === 'Contact' && f.key !== 'tags' && f.key !== 'dnd').map((f) => `<span class="mono">{{contact.${esc(f.key === 'name' ? 'full_name' : f.key)}}}</span>`).join(' · ')}</p></div>`;
}
function cfModal(id) {
  const d = id ? S.cfDefs.find((x) => x.id === id) : { label: '', field_type: 'text', options: [] };
  openModal(`${modalHead(id ? 'Edit custom field' : 'New custom field')}<div class="fg"><label>Label</label><input id="cf-label" value="${esc(d.label)}" placeholder="Property Value"></div>
  <div class="fg"><label>Type</label><select id="cf-type" onchange="$('#cf-opts-wrap').style.display=this.value==='dropdown'?'':'none'">${S.cfTypes.map((t) => `<option ${t === d.field_type ? 'selected' : ''}>${t}</option>`).join('')}</select></div>
  <div class="fg" id="cf-opts-wrap" style="${d.field_type === 'dropdown' ? '' : 'display:none'}"><label>Dropdown options (comma separated)</label><input id="cf-opts" value="${esc((d.options || []).join(', '))}"></div>
  ${id ? `<div class="hint">Variable: <span class="mono">{{contact.${esc(d.field_key)}}}</span> (the key can't change)</div>` : '<div class="hint">The variable key is generated from the label.</div>'}
  <div class="modal-foot"><button class="btn-sec" onclick="closeModal(this)">Cancel</button><button id="cf-go">Save</button></div>`);
  $('#cf-go').onclick = async (e) => {
    const body = { label: $('#cf-label').value.trim(), field_type: $('#cf-type').value, options: $('#cf-opts').value };
    if (await act(() => (id ? patch(`/custom-fields/${id}`, body) : post('/custom-fields', body)), 'Field saved')) { closeModal(e.target); setFields(); }
  };
}
async function cfDelete(id) { const d = S.cfDefs.find((x) => x.id === id); if (confirm(`Delete "${d.label}"? Its values are removed from every contact.`) && await act(() => del(`/custom-fields/${id}`), 'Field deleted')) setFields(); }
async function setTags() {
  await refreshTags();
  $('#set-body').innerHTML = `<div class="card" style="max-width:760px"><div class="card-head"><h3>Tags</h3></div>
  <div class="row" style="margin-bottom:12px"><input id="tg-new" placeholder="New tag name" class="grow"><input type="color" id="tg-color" value="#8c72f5"><button onclick="tagCreate()">Add tag</button></div>
  <div class="table-wrap"><table><thead><tr><th>Tag</th><th>Contacts</th><th>Color</th><th></th></tr></thead><tbody>${S.tags.map((t) => `<tr><td>${tagHtml(t)}</td><td>${t.contact_count.toLocaleString()}</td><td><input type="color" value="${esc(t.color)}" onchange="tagColor(${t.id},this.value)"></td><td><div class="row" style="gap:4px;flex-wrap:nowrap"><button class="btn-sec btn-sm" onclick="tagRename(${t.id})">Rename</button><button class="icon-btn" onclick="tagDelete(${t.id})">${ic('trash')}</button></div></td></tr>`).join('') || '<tr><td colspan="4" class="empty">No tags</td></tr>'}</tbody></table></div></div>`;
}
async function tagCreate() { const name = $('#tg-new').value.trim(); if (!name) return; if (await act(() => post('/tags', { name, color: $('#tg-color').value }), 'Tag created')) setTags(); }
async function tagColor(id, color) { await act(() => patch(`/tags/${id}`, { color })); await refreshTags(); }
async function tagRename(id) { const t = S.tags.find((x) => x.id === id); const name = prompt('Rename tag (workflows that use the old name must be updated):', t.name); if (name && await act(() => patch(`/tags/${id}`, { name }), 'Renamed')) setTags(); }
async function tagDelete(id) { const t = S.tags.find((x) => x.id === id); if (confirm(`Delete tag "${t.name}"? It is removed from ${t.contact_count} contacts.`) && await act(() => del(`/tags/${id}`), 'Deleted')) setTags(); }
async function setTeam() {
  const [u, a] = await Promise.all([api('/users'), api('/accounts')]);
  const accts = [a.home, ...a.sub_accounts].filter(Boolean);
  $('#set-body').innerHTML = `<div class="card"><h3>Team members</h3><div class="table-wrap"><table><thead><tr><th>Email</th><th>Name</th><th>Account</th><th>Last sign-in</th><th></th></tr></thead><tbody>${u.users.map((x) => `<tr><td>${esc(x.email)}${x.id === u.me ? ' <span class="muted small">(you)</span>' : ''}</td><td>${esc(x.name)}</td><td>${esc(x.account_name)}</td><td class="small">${fmtDate(x.last_login_at)}</td><td>${x.id === u.me ? '' : `<button class="btn-sec btn-sm" onclick="removeUser(${x.id})">Remove</button>`}</td></tr>`).join('')}</tbody></table></div>
  <div class="section-title">Invite someone</div><div class="row"><input id="iv-email" type="email" placeholder="email@company.com" style="max-width:260px"><input id="iv-name" placeholder="Name" style="max-width:180px"><select id="iv-acct" style="max-width:220px">${accts.map((x) => `<option value="${x.id}" ${x.id === a.current.id ? 'selected' : ''}>${esc(x.name)}</option>`).join('')}</select><button onclick="inviteUser()">Send invite</button></div>
  <div class="hint">They sign in with their email and a 6-digit code — no password. Users added to a sub-account only see that sub-account.</div></div>`;
}
async function inviteUser() { const body = { email: $('#iv-email').value.trim(), name: $('#iv-name').value.trim(), account_id: +$('#iv-acct').value }; const r = await act(() => post('/users', body)); if (r) { toast(r.email_sent ? 'Invite emailed' : 'User added, but the invite email failed to send', r.email_sent ? 'ok' : 'err'); setTeam(); } }
async function removeUser(id) { if (confirm('Remove this user? They will no longer be able to sign in.') && await act(() => del(`/users/${id}`), 'Removed')) setTeam(); }
async function setAccounts() {
  const a = await api('/accounts');
  const isAgency = a.home && !a.home.parent_account_id;
  $('#set-body').innerHTML = `<div class="card"><div class="card-head"><h3>Sub-accounts</h3>${isAgency ? '<button onclick="newSubAccount()">+ New sub-account</button>' : ''}</div>
  <p class="muted small" style="margin-bottom:12px">Each sub-account (client) has its own contacts, number, campaigns and workflows. Use the switcher at the top-left to work inside one.</p>
  <div class="table-wrap"><table><thead><tr><th>Name</th><th>Phone</th><th>Created</th><th></th></tr></thead><tbody>${[a.home, ...a.sub_accounts].filter(Boolean).map((x) => `<tr><td><b>${esc(x.name)}</b>${x.id === a.home.id ? ' <span class="muted small">(main)</span>' : ''}${x.id === a.current.id ? ' <span class="pill st-active">current</span>' : ''}</td><td>${esc(fmtPhone(x.twilio_phone)) || '<span class="muted">—</span>'}</td><td class="small">${fmtDate(x.created_at)}</td><td>${x.id === a.current.id ? '' : `<button class="btn-sec btn-sm" onclick="switchAccount(${x.id})">Switch to</button>`}</td></tr>`).join('')}</tbody></table></div></div>`;
}
function setApi(s) {
  $('#set-body').innerHTML = `<div class="card" style="max-width:860px"><h3>API key</h3><div class="code-box" id="api-key">${esc(s.api_key)}</div><div class="row" style="margin-top:8px"><button class="btn-sec btn-sm" onclick="navigator.clipboard.writeText($('#api-key').textContent).then(()=>toast('Copied'))">Copy</button><span class="muted small">Send as the X-API-Key header. Treat it like a password.</span></div>
  <div class="section-title">Examples</div><div class="code-box">curl -H "X-API-Key: ${esc(s.api_key)}" "${esc(location.origin)}/api/contacts?q=smith&per_page=50"

curl -X POST -H "X-API-Key: …" -H "Content-Type: application/json" \\
  -d '{"first_name":"Jane","phone":"5551234567","tags":"hot lead","custom_fields":{"property_value":350000}}' \\
  ${esc(location.origin)}/api/contacts

# Filter: contacts tagged "hot" created in the last 7 days
curl -G -H "X-API-Key: …" ${esc(location.origin)}/api/contacts \\
  --data-urlencode 'filters=[{"field":"tags","operator":"has_tag","value":"hot"},{"field":"created_at","operator":"in_last_days","value":"7"}]'</div>
  <div class="section-title">Inbound webhooks</div><div class="small muted">Twilio inbound SMS: <span class="mono">${esc(s.inbound_sms_webhook)}</span><br>Other providers: <span class="mono">${esc(s.generic_inbound_webhook)}</span></div></div>`;
}


// =====================================================================
// CONTACT PICKER (typeahead used by opportunity / appointment modals)
// =====================================================================
function contactPicker(id, preset) {
  return `<div class="cpick" id="${id}-wrap"><input type="hidden" id="${id}" value="${preset?.contact_id || ''}">
  <input id="${id}-q" placeholder="Search contacts by name, phone or email…" value="${esc(preset?.contact_name || '')}" autocomplete="off" oninput="cpSearch('${id}')">
  <div class="cpick-list" id="${id}-list"></div></div>`;
}
const cpSearch = debounce(async (id) => {
  const q = $(`#${id}-q`).value.trim();
  const list = $(`#${id}-list`);
  $(`#${id}`).value = '';
  if (!q) { list.innerHTML = ''; return; }
  const d = await api('/contacts?' + qs({ q, per_page: 8 })).catch(() => ({ contacts: [] }));
  list.innerHTML = d.contacts.map((c) => `<div class="pop-item" data-id="${c.id}" data-name="${esc(displayName(c))}"><span>${esc(displayName(c))}</span><code>${esc(fmtPhone(c.phone) || c.email)}</code></div>`).join('') || `<div class="pop-item muted" data-new="1">No match — a new contact will be created</div>`;
  list.onclick = (e) => { const it = e.target.closest('.pop-item'); if (!it || it.dataset.new) return; $(`#${id}`).value = it.dataset.id; $(`#${id}-q`).value = it.dataset.name; list.innerHTML = ''; };
}, 250);

// =====================================================================
// OPPORTUNITIES (pipeline board)
// =====================================================================
const OP = { pipelineId: null, status: 'open', q: '', view: 'board', rows: [] };
async function refreshPipelines() { S.pipelines = (await api('/pipelines')).pipelines; }
async function pageOpportunities() {
  await refreshPipelines();
  if (!S.pipelines.find((p) => p.id === OP.pipelineId)) OP.pipelineId = S.pipelines[0]?.id;
  $('#topbar-right').innerHTML = `<button class="btn-sec" onclick="openPipelineEditor()">${ic('settings')}Pipelines</button><button onclick="openOppModal()">${ic('plus')}Opportunity</button>`;
  $('#page').innerHTML = `<div class="toolbar">
    <select id="op-pipe" style="width:auto" onchange="OP.pipelineId=+this.value;loadOpps()">${S.pipelines.map((p) => `<option value="${p.id}" ${p.id === OP.pipelineId ? 'selected' : ''}>${esc(p.name)}</option>`).join('')}</select>
    <select style="width:auto" onchange="OP.status=this.value;loadOpps()">${['open', 'won', 'lost', 'abandoned', 'all'].map((s) => `<option value="${s}" ${OP.status === s ? 'selected' : ''}>${s === 'all' ? 'All statuses' : s[0].toUpperCase() + s.slice(1)}</option>`).join('')}</select>
    <input type="search" placeholder="Search opportunities…" value="${esc(OP.q)}" oninput="OP.q=this.value;loadOppsDebounced()" style="max-width:260px">
    <span class="grow"></span><span id="op-total" class="muted"></span>
    <div class="row" style="gap:2px"><button class="btn-sm ${OP.view === 'board' ? '' : 'btn-sec'}" onclick="OP.view='board';renderOpps()">Board</button><button class="btn-sm ${OP.view === 'list' ? '' : 'btn-sec'}" onclick="OP.view='list';renderOpps()">List</button></div></div>
  <div id="op-body"></div>`;
  await loadOpps();
}
const loadOppsDebounced = debounce(() => loadOpps(), 300);
async function loadOpps() {
  const d = await act(() => api('/opportunities?' + qs({ pipeline_id: OP.pipelineId || '', status: OP.status, q: OP.q }))); if (!d) return;
  OP.rows = d.opportunities; renderOpps();
}
function renderOpps() {
  const el = $('#op-body'); if (!el) return;
  const p = S.pipelines.find((x) => x.id === OP.pipelineId);
  if (!p) { el.innerHTML = '<div class="card empty">No pipelines yet</div>'; return; }
  const total = OP.rows.reduce((s, o) => s + (o.value || 0), 0);
  $('#op-total').textContent = `${OP.rows.length} opportunities · ${money(total)}`;
  if (OP.view === 'list') {
    el.innerHTML = `<div class="card"><div class="table-wrap"><table><thead><tr><th>Opportunity</th><th>Contact</th><th>Stage</th><th>Status</th><th>Value</th><th>Updated</th></tr></thead><tbody>${OP.rows.map((o) => `<tr><td><span class="link" onclick="openOppModal(${o.id})">${esc(o.name)}</span></td><td><span class="link" onclick="openContact(${o.contact_id})">${esc(o.contact_name || fmtPhone(o.contact_phone) || o.contact_email)}</span></td><td>${esc(o.stage_name)}</td><td>${pill(o.status)}</td><td>${money(o.value)}</td><td class="small">${fmtDate(o.updated_at)}</td></tr>`).join('') || '<tr><td colspan="6" class="empty">No opportunities</td></tr>'}</tbody></table></div></div>`;
    return;
  }
  el.innerHTML = `<div class="board">${p.stages.map((s) => { const items = OP.rows.filter((o) => o.stage_id === s.id); return `<div class="board-col" data-stage="${s.id}" ondragover="event.preventDefault();this.classList.add('over')" ondragleave="this.classList.remove('over')" ondrop="oppDrop(event,${s.id})">
    <div class="board-head"><b>${esc(s.name)}</b><span class="muted small">${items.length} · ${money(items.reduce((a, o) => a + (o.value || 0), 0))}</span></div>
    <div class="board-cards">${items.map((o) => `<div class="opp-card" draggable="true" ondragstart="event.dataTransfer.setData('text/plain','${o.id}')" onclick="openOppModal(${o.id})"><div class="row" style="justify-content:space-between;gap:6px"><b>${esc(o.name)}</b>${o.status !== 'open' ? pill(o.status) : ''}</div>${o.contact_name && o.contact_name === o.name ? `<div class="muted small">${esc(fmtPhone(o.contact_phone) || o.contact_email)}</div>` : `<div class="muted small">${esc(o.contact_name || fmtPhone(o.contact_phone) || o.contact_email)}</div>`}<div class="row" style="justify-content:space-between;margin-top:6px"><span class="opp-val">${money(o.value)}</span><span class="muted small">${fmtDate(o.stage_changed_at || o.updated_at, false)}</span></div></div>`).join('')}</div>
    <button class="btn-link small" style="margin-top:6px" onclick="openOppModal(null,{stage_id:${s.id}})">+ Add</button></div>`; }).join('')}</div>`;
}
async function oppDrop(e, stageId) {
  e.preventDefault(); e.currentTarget.classList.remove('over');
  const id = +e.dataTransfer.getData('text/plain');
  const o = OP.rows.find((x) => x.id === id); if (!o || o.stage_id === stageId) return;
  o.stage_id = stageId; renderOpps();
  if (!(await act(() => patch(`/opportunities/${id}`, { stage_id: stageId }), 'Moved'))) loadOpps();
  else refreshPipelines();
}
async function openOppModal(id, preset = {}) {
  if (!S.pipelines.length) await refreshPipelines();
  let o = { name: '', value: '', status: 'open', pipeline_id: preset.pipeline_id || OP.pipelineId || S.pipelines[0]?.id, stage_id: preset.stage_id || '', source: '', notes: '', contact_id: preset.contact_id, contact_name: preset.contact_name };
  if (id) {
    const d = await act(() => api(`/opportunities?status=all`)); if (!d) return;
    const f = d.opportunities.find((x) => x.id === id); if (!f) return toast('Opportunity not found', 'err');
    o = f;
  }
  const stagesFor = (pid) => (S.pipelines.find((p) => String(p.id) === String(pid))?.stages || []).map((s) => `<option value="${s.id}" ${String(s.id) === String(o.stage_id) ? 'selected' : ''}>${esc(s.name)}</option>`).join('');
  const m = openModal(`${modalHead(id ? 'Edit opportunity' : 'New opportunity')}
  ${id ? `<div class="fg"><label>Contact</label><div><span class="link" onclick="openContact(${o.contact_id})">${esc(o.contact_name || fmtPhone(o.contact_phone) || o.contact_email)}</span></div></div>` : `<div class="fg"><label>Contact</label>${contactPicker('op-contact', preset)}<div class="hint">Pick an existing contact, or type a new name and fill phone/email below.</div></div>
  <div class="grid2" id="op-newc"><div class="fg"><label>New contact phone</label><input id="op-nphone"></div><div class="fg"><label>New contact email</label><input id="op-nemail"></div></div>`}
  <div class="fg"><label>Opportunity name</label><input id="op-name" value="${esc(o.name)}" placeholder="Defaults to the contact's name"></div>
  <div class="grid3"><div class="fg"><label>Pipeline</label><select id="op-pipe-sel" onchange="opStages(this.value)">${S.pipelines.map((p) => `<option value="${p.id}" ${String(p.id) === String(o.pipeline_id) ? 'selected' : ''}>${esc(p.name)}</option>`).join('')}</select></div>
  <div class="fg"><label>Stage</label><select id="op-stage">${stagesFor(o.pipeline_id)}</select></div>
  <div class="fg"><label>Status</label><select id="op-status">${['open', 'won', 'lost', 'abandoned'].map((s) => `<option ${o.status === s ? 'selected' : ''}>${s}</option>`).join('')}</select></div></div>
  <div class="grid2"><div class="fg"><label>Value ($)</label><input id="op-value" type="number" step="any" value="${esc(o.value)}"></div><div class="fg"><label>Source</label><input id="op-source" value="${esc(o.source)}"></div></div>
  <div class="fg"><label>Notes</label><textarea id="op-notes" rows="2">${esc(o.notes)}</textarea></div>
  <div class="modal-foot">${id ? '<button class="btn-danger" id="op-del" style="margin-right:auto">Delete</button>' : ''}<button class="btn-sec" onclick="closeModal(this)">Cancel</button><button id="op-go">Save</button></div>`, 'wide');
  if (id) $('#op-del').onclick = async (e) => { if (confirm('Delete this opportunity?') && await act(() => del(`/opportunities/${id}`), 'Deleted')) { closeModal(e.target); afterOppChange(); } };
  $('#op-go').onclick = async (e) => {
    const body = { name: $('#op-name').value.trim(), pipeline_id: +$('#op-pipe-sel').value, stage_id: +$('#op-stage').value, status: $('#op-status').value, value: $('#op-value').value || 0, source: $('#op-source').value, notes: $('#op-notes').value };
    if (!id) {
      const cid = $('#op-contact').value;
      if (cid) body.contact_id = +cid;
      else {
        const nm = $('#op-contact-q').value.trim();
        body.new_contact = { name: nm, phone: $('#op-nphone').value.trim(), email: $('#op-nemail').value.trim() };
        if (!nm && !body.new_contact.phone && !body.new_contact.email) return toast('Pick a contact or enter a new one', 'err');
      }
    }
    const r = await act(() => (id ? patch(`/opportunities/${id}`, body) : post('/opportunities', body)), 'Opportunity saved');
    if (r) { closeModal(e.target); afterOppChange(); }
  };
  return m;
}
function opStages(pid) { const p = S.pipelines.find((x) => String(x.id) === String(pid)); $('#op-stage').innerHTML = (p ? p.stages : []).map((s) => `<option value="${s.id}">${esc(s.name)}</option>`).join(''); }
function afterOppChange() { refreshPipelines(); if (location.hash.startsWith('#/opportunities')) loadOpps(); if ($('#cd-modal') && CD) { CD._tab = 'opps'; cdReload(); } }
function openPipelineEditor() {
  const render = () => `${modalHead('Pipelines')}<p class="muted small" style="margin-bottom:12px">Rename stages, drag order with ↑↓, add or remove stages. Deals in a removed stage move to the first stage.</p>
  ${S.pipelines.map((p, pi) => `<div class="card" style="background:var(--card2)"><div class="row" style="margin-bottom:10px"><input value="${esc(p.name)}" class="grow" oninput="S.pipelines[${pi}].name=this.value"><button class="btn-sm" onclick="savePipeline(${pi})">Save</button><button class="icon-btn" title="Delete pipeline" onclick="deletePipeline(${pi})">${ic('trash')}</button></div>
    ${p.stages.map((s, si) => `<div class="row" style="margin-bottom:6px"><span class="muted small" style="width:18px">${si + 1}</span><input value="${esc(s.name)}" class="grow" oninput="S.pipelines[${pi}].stages[${si}].name=this.value"><span class="muted small" style="width:70px">${s.open_count || 0} deals</span><button class="icon-btn" onclick="stageMove(${pi},${si},-1)">↑</button><button class="icon-btn" onclick="stageMove(${pi},${si},1)">↓</button><button class="icon-btn" onclick="stageDel(${pi},${si})">✕</button></div>`).join('')}
    <button class="btn-sec btn-sm" onclick="S.pipelines[${pi}].stages.push({name:'New stage'});rerenderPipes()">+ Add stage</button></div>`).join('')}
  <div class="row"><input id="np-name" placeholder="New pipeline name (e.g. Roofing Jobs)" class="grow"><button onclick="newPipeline()">+ Create pipeline</button></div>`;
  const m = openModal(render(), 'wide'); m.id = 'pipe-modal';
  window.rerenderPipes = () => { $('#pipe-modal .modal').innerHTML = render(); };
}
function stageMove(pi, si, d) { const st = S.pipelines[pi].stages; const j = si + d; if (j < 0 || j >= st.length) return; [st[si], st[j]] = [st[j], st[si]]; rerenderPipes(); }
function stageDel(pi, si) { const s = S.pipelines[pi].stages[si]; if (S.pipelines[pi].stages.length < 2) return toast('A pipeline needs at least one stage', 'err'); if (s.open_count && !confirm(`"${s.name}" has ${s.open_count} open deals. They'll move to the first stage when you save. Continue?`)) return; S.pipelines[pi].stages.splice(si, 1); rerenderPipes(); }
async function savePipeline(pi) { const p = S.pipelines[pi]; if (await act(() => patch(`/pipelines/${p.id}`, { name: p.name, stages: p.stages.map((s) => ({ id: s.id, name: s.name })) }), 'Pipeline saved')) { await refreshPipelines(); rerenderPipes(); if (location.hash.startsWith('#/opportunities')) pageOpportunities(); } }
async function deletePipeline(pi) {
  const p = S.pipelines[pi]; if (!confirm(`Delete pipeline "${p.name}"?`)) return;
  try { await del(`/pipelines/${p.id}`); } catch (e) { if (e.status === 409 && confirm(e.message + '\nDelete it AND all its opportunities?')) { if (!(await act(() => api(`/pipelines/${p.id}?force=1`, { method: 'DELETE' })))) return; } else { if (e.status !== 409) toast(e.message, 'err'); return; } }
  toast('Pipeline deleted'); await refreshPipelines(); rerenderPipes(); if (location.hash.startsWith('#/opportunities')) pageOpportunities();
}
async function newPipeline() { const name = $('#np-name').value.trim(); if (!name) return; if (await act(() => post('/pipelines', { name }), 'Pipeline created')) { await refreshPipelines(); rerenderPipes(); if (location.hash.startsWith('#/opportunities')) pageOpportunities(); } }

// =====================================================================
// CALENDARS + APPOINTMENTS
// =====================================================================
const CAL = { view: 'upcoming', calId: '' };
async function refreshCalendars() { S.calendars = (await api('/calendars')).calendars; }
async function pageCalendars() {
  await refreshCalendars();
  $('#topbar-right').innerHTML = `<button class="btn-sec" onclick="openCalendarEditor()">${ic('plus')}New Calendar</button><button onclick="openApptModal()">${ic('plus')}Appointment</button>`;
  $('#page').innerHTML = `<div class="card"><div class="card-head"><h3>Booking calendars</h3></div>
    ${S.calendars.length ? `<div class="table-wrap" style="max-height:none;min-height:0"><table><thead><tr><th>Calendar</th><th>Length</th><th>Public booking link</th><th>Status</th><th></th></tr></thead><tbody>${S.calendars.map((c) => `<tr><td><b>${esc(c.name)}</b></td><td>${c.duration} min</td><td><a href="${esc(c.booking_url)}" target="_blank">${esc(c.booking_url)}</a> <button class="btn-sec btn-sm" onclick="navigator.clipboard.writeText(${esc(JSON.stringify(c.booking_url))}).then(()=>toast('Link copied'))">Copy</button></td><td>${c.active ? pill('active') : pill('paused')}${c.google_connection_id ? ` <span class="pill st-completed" title="Synced with Google Calendar">Google</span>` : ''}</td><td><div class="row" style="gap:4px;flex-wrap:nowrap"><button class="btn-sec btn-sm" onclick="openCalendarEditor(${c.id})">Edit</button><button class="icon-btn" onclick="deleteCalendar(${c.id})">${ic('trash')}</button></div></td></tr>`).join('')}</tbody></table></div>
    <div class="hint" style="margin-top:8px">Put the booking link in texts with the variable <span class="mono">{{calendar.your_slug}}</span> (Variables → Business), on your website, or in your email signature.</div>` : '<div class="empty">Create a calendar to get a public booking page like Calendly / HighLevel.</div>'}</div>
  <div class="card"><div class="card-head"><h3>Appointments</h3><div class="row"><select style="width:auto" onchange="CAL.calId=this.value;loadAppts()"><option value="">All calendars</option>${S.calendars.map((c) => `<option value="${c.id}" ${String(c.id) === String(CAL.calId) ? 'selected' : ''}>${esc(c.name)}</option>`).join('')}</select>
    <select style="width:auto" onchange="CAL.view=this.value;loadAppts()">${[['upcoming', 'Upcoming'], ['past', 'Past'], ['cancelled', 'Cancelled']].map(([k, l]) => `<option value="${k}" ${CAL.view === k ? 'selected' : ''}>${l}</option>`).join('')}</select></div></div><div id="appt-list"></div></div>`;
  await loadAppts();
}
async function loadAppts() {
  const now = new Date().toISOString();
  const params = { calendar_id: CAL.calId };
  if (CAL.view === 'upcoming') Object.assign(params, { from: now });
  if (CAL.view === 'past') Object.assign(params, { to: now, order: 'desc' });
  if (CAL.view === 'cancelled') Object.assign(params, { status: 'cancelled', order: 'desc' });
  const d = await act(() => api('/appointments?' + qs(params))); if (!d) return;
  let rows = d.appointments;
  if (CAL.view === 'upcoming') rows = rows.filter((a) => a.status !== 'cancelled');
  const groups = {};
  rows.forEach((a) => { const k = new Date(a.start_at).toLocaleDateString([], { weekday: 'long', month: 'long', day: 'numeric', year: 'numeric' }); (groups[k] = groups[k] || []).push(a); });
  $('#appt-list').innerHTML = Object.entries(groups).map(([day, items]) => `<div class="section-title">${esc(day)}</div>${items.map((a) => `<div class="timeline-item"><div class="tl-ico">${ic('calendar')}</div><div class="grow"><b>${new Date(a.start_at).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })} – ${new Date(a.end_at).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}</b> · <span class="link" onclick="openContact(${a.contact_id})">${esc(a.contact_name || fmtPhone(a.contact_phone) || a.contact_email)}</span> ${pill(a.status)}<div class="muted small">${esc(a.calendar_name)}${a.contact_phone ? ' · ' + esc(fmtPhone(a.contact_phone)) : ''}${a.notes ? ' · ' + esc(a.notes) : ''}</div></div>
    <select style="width:auto" onchange="setApptStatus(${a.id},this.value)">${['confirmed', 'showed', 'noshow', 'cancelled'].map((s) => `<option value="${s}" ${a.status === s ? 'selected' : ''}>${{ confirmed: 'Confirmed', showed: 'Showed', noshow: 'No-show', cancelled: 'Cancelled' }[s]}</option>`).join('')}</select><button class="btn-sec btn-sm" onclick="openApptModal(${a.id})">Edit</button></div>`).join('')}`).join('') || '<div class="empty">No appointments</div>';
}
async function setApptStatus(id, status) { if (await act(() => patch(`/appointments/${id}`, { status }), 'Updated')) loadAppts(); }
async function deleteCalendar(id) { const c = S.calendars.find((x) => x.id === id); if (confirm(`Delete calendar "${c.name}" and all its appointments? The booking link will stop working.`) && await act(() => del(`/calendars/${id}`), 'Calendar deleted')) pageCalendars(); }
const DAY_LABELS = { mon: 'Monday', tue: 'Tuesday', wed: 'Wednesday', thu: 'Thursday', fri: 'Friday', sat: 'Saturday', sun: 'Sunday' };
function openCalendarEditor(id) {
  const c = id ? S.calendars.find((x) => x.id === id) : { name: '', description: '', duration: 30, slot_interval: 30, buffer_minutes: 0, min_notice_minutes: 120, days_ahead: 30, timezone: S.settings?.timezone || S.me?.timezone || 'America/New_York', availability: { mon: [['09:00', '17:00']], tue: [['09:00', '17:00']], wed: [['09:00', '17:00']], thu: [['09:00', '17:00']], fri: [['09:00', '17:00']], sat: [], sun: [] }, confirmation_sms: "Hi {{contact.first_name|there}}, you're booked with {{location.name}} for {{appointment.date_time}}. Need to cancel? {{appointment.cancel_link}}", notify_owner: 1, active: 1, slug: '' };
  const av = c.availability || {};
  openModal(`${modalHead(id ? 'Edit calendar' : 'New booking calendar')}
  <div class="grid2"><div class="fg"><label>Calendar name</label><input id="ce-name" value="${esc(c.name)}" placeholder="Free Estimate"></div><div class="fg"><label>Booking link</label><div class="row" style="gap:4px;flex-wrap:nowrap"><span class="muted small">/book/</span><input id="ce-slug" value="${esc(c.slug)}" placeholder="auto"></div></div></div>
  <div class="fg"><label>Description (shown on booking page)</label><textarea id="ce-desc" rows="2">${esc(c.description)}</textarea></div>
  <div class="grid3"><div class="fg"><label>Appointment length (min)</label><input id="ce-dur" type="number" value="${c.duration}"></div><div class="fg"><label>Slot every (min)</label><input id="ce-int" type="number" value="${c.slot_interval}"></div><div class="fg"><label>Buffer between (min)</label><input id="ce-buf" type="number" value="${c.buffer_minutes}"></div></div>
  <div class="grid3"><div class="fg"><label>Minimum notice (hours)</label><input id="ce-notice" type="number" step="any" value="${c.min_notice_minutes / 60}"></div><div class="fg"><label>Bookable days ahead</label><input id="ce-ahead" type="number" value="${c.days_ahead}"></div><div class="fg"><label>Timezone</label><select id="ce-tz">${[...new Set([c.timezone, ...TZS])].filter(Boolean).map((t) => `<option ${t === c.timezone ? 'selected' : ''}>${esc(t)}</option>`).join('')}</select></div></div>
  <div class="section-title">Weekly availability</div>
  ${Object.keys(DAY_LABELS).map((d) => { const w = (av[d] || [])[0]; return `<div class="row" style="margin-bottom:6px"><label class="check" style="width:130px"><input type="checkbox" id="ce-on-${d}" ${w ? 'checked' : ''}> ${DAY_LABELS[d]}</label><input type="time" id="ce-a-${d}" value="${w ? w[0] : '09:00'}" style="width:130px"><span class="muted">to</span><input type="time" id="ce-b-${d}" value="${w ? w[1] : '17:00'}" style="width:130px"></div>`; }).join('')}
  <div class="section-title">Confirmation text (sent right after booking; leave blank for none)</div>${composer('ce-sms', c.confirmation_sms || '', { rows: 3 })}
  <div class="row" style="margin-top:10px"><label class="check"><input type="checkbox" id="ce-notify" ${c.notify_owner ? 'checked' : ''}> Email me when someone books</label><label class="check"><input type="checkbox" id="ce-active" ${c.active ? 'checked' : ''}> Booking page active</label></div>
  <div class="hint">For reminders, use the "Appointment Reminders" workflow template.</div>
  <div class="section-title">${ic('google', 'sm')} Google Calendar sync</div><div id="ce-google"><span class="muted small">Loading…</span></div>
  <div class="modal-foot"><button class="btn-sec" onclick="closeModal(this)">Cancel</button><button id="ce-go">Save calendar</button></div>`, 'wide');
  ceGoogle(c);
  $('#ce-go').onclick = async (e) => {
    const availability = {};
    Object.keys(DAY_LABELS).forEach((d) => { availability[d] = $(`#ce-on-${d}`).checked ? [[$(`#ce-a-${d}`).value, $(`#ce-b-${d}`).value]] : []; });
    const body = { name: $('#ce-name').value.trim(), description: $('#ce-desc').value, duration: +$('#ce-dur').value, slot_interval: +$('#ce-int').value, buffer_minutes: +$('#ce-buf').value || 0,
      min_notice_minutes: Math.round((+$('#ce-notice').value || 0) * 60), days_ahead: +$('#ce-ahead').value, timezone: $('#ce-tz').value, availability, confirmation_sms: $('#ce-sms').value,
      notify_owner: $('#ce-notify').checked ? 1 : 0, active: $('#ce-active').checked ? 1 : 0 };
    if ($('#ce-slug').value.trim()) body.slug = $('#ce-slug').value.trim();
    if ($('#ce-gconn')) { body.google_connection_id = $('#ce-gconn').value || null; body.google_calendar_id = $('#ce-gcal')?.value || ''; body.google_check_busy = $('#ce-gbusy')?.checked ? 1 : 0; }
    if (await act(() => (id ? patch(`/calendars/${id}`, body) : post('/calendars', body)), 'Calendar saved')) { closeModal(e.target); await refreshFields(); pageCalendars(); }
  };
}
async function ceGoogle(c) {
  const box = $('#ce-google'); if (!box) return;
  const d = await api('/integrations').catch(() => null); if (!d || !$('#ce-google')) return;
  const gg = d.google;
  if (!gg.configured || !gg.connections.length) { box.innerHTML = `<p class="muted small">Connect Google Calendar in <a href="#/settings/integrations" onclick="closeModal(this)">Settings → Integrations</a> to block busy times and add bookings to Google.</p>`; return; }
  box.innerHTML = `<div class="grid2"><div class="fg"><label>Google account</label><select id="ce-gconn" onchange="ceGoogleCals()"><option value="">Don't sync</option>${gg.connections.map((x) => `<option value="${x.id}" ${x.id === c.google_connection_id ? 'selected' : ''}>${esc(x.google_email)}</option>`).join('')}</select></div>
    <div class="fg"><label>Google calendar</label><select id="ce-gcal" data-cur="${esc(c.google_calendar_id || '')}"></select></div></div>
    <label class="check"><input type="checkbox" id="ce-gbusy" ${c.google_check_busy !== 0 ? 'checked' : ''}> Block booking times that are busy on this Google calendar</label>
    <div class="hint">New bookings, reschedules and cancellations are written to the chosen Google calendar.</div>`;
  ceGoogleCals();
}
async function ceGoogleCals() {
  const sel = $('#ce-gcal'), conn = $('#ce-gconn').value;
  if (!conn) { sel.innerHTML = '<option value="">—</option>'; sel.disabled = true; return; }
  sel.disabled = false; sel.innerHTML = '<option>Loading…</option>';
  const d = await act(() => api(`/integrations/google/${conn}/calendars`));
  if (!d) { sel.innerHTML = '<option value="primary">Primary calendar</option>'; return; }
  const cur = sel.dataset.cur;
  sel.innerHTML = d.calendars.map((x) => `<option value="${esc(x.id)}" ${x.id === cur || (!cur && x.primary) ? 'selected' : ''}>${esc(x.name)}${x.primary ? ' (primary)' : ''}</option>`).join('');
}
async function openApptModal(id, preset = {}) {
  await refreshCalendars();
  if (!S.calendars.length) { toast('Create a calendar first (Calendars → New Calendar)', 'err'); return; }
  let a = { calendar_id: S.calendars[0].id, start_at: '', notes: '', title: '', contact_id: preset.contact_id, contact_name: preset.contact_name, status: 'confirmed' };
  if (id) { const d = await act(() => api('/appointments?' + qs({ order: 'desc' }))); const f = d?.appointments.find((x) => x.id === id); if (!f) return toast('Appointment not found', 'err'); a = f; }
  const local = (iso) => { if (!iso) return ''; const d = new Date(iso); d.setMinutes(d.getMinutes() - d.getTimezoneOffset()); return d.toISOString().slice(0, 16); };
  openModal(`${modalHead(id ? 'Edit appointment' : 'New appointment')}
  ${id ? `<div class="fg"><label>Contact</label><span class="link" onclick="openContact(${a.contact_id})">${esc(a.contact_name || fmtPhone(a.contact_phone))}</span></div>` : `<div class="fg"><label>Contact</label>${contactPicker('ap-contact', preset)}</div>`}
  <div class="grid2"><div class="fg"><label>Calendar</label><select id="ap-cal" ${id ? 'disabled' : ''}>${S.calendars.map((c) => `<option value="${c.id}" ${c.id === a.calendar_id ? 'selected' : ''}>${esc(c.name)} (${c.duration} min)</option>`).join('')}</select></div>
  <div class="fg"><label>Date & time (your local time)</label><input type="datetime-local" id="ap-start" value="${local(a.start_at)}"></div></div>
  <div class="fg"><label>Notes</label><textarea id="ap-notes" rows="2">${esc(a.notes)}</textarea></div>
  ${id ? `<div class="fg"><label>Status</label><select id="ap-status">${['confirmed', 'showed', 'noshow', 'cancelled'].map((s) => `<option ${a.status === s ? 'selected' : ''}>${s}</option>`).join('')}</select></div>` : '<label class="check"><input type="checkbox" id="ap-confirm" checked> Send the calendar\'s confirmation text</label>'}
  <label class="check" style="margin-top:6px"><input type="checkbox" id="ap-force"> Allow double-booking</label>
  <div class="modal-foot">${id ? '<button class="btn-danger" id="ap-del" style="margin-right:auto">Delete</button>' : ''}<button class="btn-sec" onclick="closeModal(this)">Cancel</button><button id="ap-go">Save</button></div>`, 'wide');
  if (id) $('#ap-del').onclick = async (e) => { if (confirm('Delete this appointment? (To keep history, set status to Cancelled instead.)') && await act(() => del(`/appointments/${id}`), 'Deleted')) { closeModal(e.target); afterApptChange(); } };
  $('#ap-go').onclick = async (e) => {
    const v = $('#ap-start').value; if (!v) return toast('Pick a date and time', 'err');
    const body = { start_at: new Date(v).toISOString(), notes: $('#ap-notes').value, allow_conflict: $('#ap-force').checked };
    let r;
    if (id) { if (local(a.start_at) === v) delete body.start_at; body.status = $('#ap-status').value; r = await act(() => patch(`/appointments/${id}`, body), 'Appointment updated'); }
    else {
      const cid = $('#ap-contact').value; if (!cid) return toast('Pick a contact from the search results', 'err');
      Object.assign(body, { contact_id: +cid, calendar_id: +$('#ap-cal').value, send_confirmation: $('#ap-confirm').checked });
      r = await act(() => post('/appointments', body), 'Appointment booked');
    }
    if (r) { closeModal(e.target); afterApptChange(); }
  };
}
function afterApptChange() { if (location.hash.startsWith('#/calendars')) loadAppts(); if ($('#cd-modal') && CD) { CD._tab = 'appts'; cdReload(); } }

// =====================================================================
// DUPLICATES + MERGE
// =====================================================================
function contactSummary(c) { return `${esc(displayName(c))}<div class="muted small">${esc(fmtPhone(c.phone))}${c.email ? ' · ' + esc(c.email) : ''}${c.company_name ? ' · ' + esc(c.company_name) : ''} · added ${fmtDate(c.created_at, false)}</div>${(c.tag_list || []).map(tagHtml).join('')}`; }
let DUP = [];
async function openDuplicates() {
  const d = await act(() => api('/contacts/duplicates')); if (!d) return;
  DUP = d.groups;
  const m = openModal(`${modalHead(`Possible duplicates (${DUP.length})`)}<div id="dup-body"></div>`, 'wide'); m.id = 'dup-modal';
  renderDup();
}
function renderDup() {
  const exact = DUP.filter((g) => g.match !== 'name').length;
  $('#dup-body').innerHTML = DUP.length ? `<p class="muted small" style="margin-bottom:10px">Pick the record to keep in each group. Merging fills its empty fields from the others and moves over all tags, notes, tasks, messages, opportunities and appointments — nothing is lost.</p>
  ${exact ? `<div class="row" style="margin-bottom:12px"><button onclick="mergeAllExact(this)">Merge all ${exact} exact phone/email matches</button><span class="muted small">keeps the oldest record in each group</span></div>` : ''}
  ${DUP.map((g, gi) => `<div class="card" style="background:var(--card2)"><div class="row" style="margin-bottom:8px"><b>Same ${esc(g.match)}:</b><span class="mono small">${esc(g.match === 'phone' ? fmtPhone(g.value) : g.value)}</span>${g.match === 'name' ? '<span class="pill st-paused">check before merging</span>' : ''}<span class="grow"></span><button class="btn-sm" onclick="mergeGroup(${gi},this)">Merge ${g.contacts.length}</button></div>
    ${g.contacts.map((c, ci) => `<label class="check" style="align-items:flex-start;margin-bottom:6px"><input type="radio" name="dup-${gi}" value="${c.id}" ${ci === 0 ? 'checked' : ''}><div>${contactSummary(c)}</div></label>`).join('')}</div>`).join('')}` : '<div class="empty">No duplicates found 🎉</div>';
}
async function mergeGroup(gi, btn) {
  const g = DUP[gi]; const primary = +$(`input[name=dup-${gi}]:checked`).value;
  btn.disabled = true;
  if (await act(() => post('/contacts/merge', { primary_id: primary, ids: g.contacts.map((c) => c.id).filter((i) => i !== primary) }), 'Merged')) { DUP.splice(gi, 1); renderDup(); if (location.hash.startsWith('#/contacts')) loadContacts(); }
  else btn.disabled = false;
}
async function mergeAllExact(btn) {
  const groups = DUP.filter((g) => g.match !== 'name');
  if (!confirm(`Merge ${groups.length} groups? The oldest record in each group is kept.`)) return;
  btn.disabled = true;
  const seen = new Set(); const payload = [];
  groups.forEach((g) => { const ids = g.contacts.map((c) => c.id).filter((i) => !seen.has(i)); if (ids.length > 1) { ids.forEach((i) => seen.add(i)); payload.push({ primary_id: ids[0], ids: ids.slice(1) }); } });
  const r = await act(() => post('/contacts/merge', { groups: payload }));
  if (r) { toast(`Merged ${r.merged} duplicate contacts`); closeModal($('#dup-modal')); if (location.hash.startsWith('#/contacts')) loadContacts(); openDuplicates(); }
  else btn.disabled = false;
}
async function mergeSelected() {
  const rows = CS.rows.filter((r) => CS.selected.has(r.id));
  const extra = [...CS.selected].filter((id) => !rows.find((r) => r.id === id));
  const all = rows.concat(await Promise.all(extra.map((id) => api(`/contacts/${id}`).then((d) => d.contact))));
  all.sort((a, b) => (a.created_at || '').localeCompare(b.created_at || ''));
  openModal(`${modalHead(`Merge ${all.length} contacts`)}<p class="muted small" style="margin-bottom:10px">Choose the record to keep. Empty fields are filled from the others; tags, notes, tasks, messages, opportunities and appointments are all moved over. The other records are then deleted.</p>
  ${all.map((c, i) => `<label class="check" style="align-items:flex-start;margin-bottom:8px"><input type="radio" name="ms" value="${c.id}" ${i === 0 ? 'checked' : ''}><div>${contactSummary(c)}</div></label>`).join('')}
  <div class="modal-foot"><button class="btn-sec" onclick="closeModal(this)">Cancel</button><button id="ms-go">Merge</button></div>`, 'wide');
  $('#ms-go').onclick = async (e) => { const p = +$('input[name=ms]:checked').value; if (await act(() => post('/contacts/merge', { primary_id: p, ids: all.map((c) => c.id).filter((i) => i !== p) }), 'Contacts merged')) { closeModal(e.target); clearSelection(); loadContacts(); openContact(p); } };
}

// ---------- start ----------
(async function init() {
  try { await Promise.all([loadMeta(), loadAccounts()]); } catch (e) { if (e.message !== 'Signed out') $('#page').innerHTML = `<div class="card empty">Couldn't load: ${esc(e.message)}</div>`; return; }
  refreshUnread();
  setInterval(refreshUnread, 30000);
  const qp = new URLSearchParams(location.search);
  if (qp.get('google') === 'connected') toast('Google Calendar connected');
  if (qp.get('google_error')) toast('Google Calendar: ' + qp.get('google_error'), 'err');
  if (qp.has('google') || qp.has('google_error')) history.replaceState(null, '', '/dashboard' + location.hash);
  route();
})();
