// Agent Dashboard front end. Talks to server.py; no build step.
const TOKEN = new URLSearchParams(location.search).get('t') || (() => { try { return sessionStorage.getItem('t') } catch (e) { return '' } })() || '';
try { sessionStorage.setItem('t', TOKEN) } catch (e) {}
const START_HASH = location.hash;
history.replaceState(null, '', location.pathname);

const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const sv = b => `<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="vertical-align:-3px">${b}</svg>`;
const I = {
  grid: sv('<rect x="4" y="4" width="6" height="6" rx="1"/><rect x="14" y="4" width="6" height="6" rx="1"/><rect x="4" y="14" width="6" height="6" rx="1"/><rect x="14" y="14" width="6" height="6" rx="1"/>'),
  list: sv('<path d="M4 6h3M4 12h3M4 18h3M11 6h9M11 12h9M11 18h9"/>'),
  timeline: sv('<path d="M3 12h4l2-6 4 12 2-6h6"/>'),
  layers: sv('<path d="M12 4l8 4-8 4-8-4z"/><path d="M4 12l8 4 8-4M4 16l8 4 8-4"/>'),
  settings: sv('<path d="M4 7h10M18 7h2M4 17h2M10 17h10"/><circle cx="16" cy="7" r="2"/><circle cx="8" cy="17" r="2"/>'),
  sparkles: sv('<path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"/><path d="M19 16v4M17 18h4"/>'),
  dots: sv('<circle cx="5" cy="12" r="1.2"/><circle cx="12" cy="12" r="1.2"/><circle cx="19" cy="12" r="1.2"/>')
};
const SC = {ok: 'Healthy', running: 'Running', late: 'Late', failed: 'Failed', stuck: 'Stuck', off: 'Off'};
const SCOL = {g: 'var(--ok)', r: 'var(--run)', l: 'var(--late)', f: 'var(--bad)', u: 'var(--line)'};
const ORDER = {stuck: 0, failed: 1, late: 2, running: 3, ok: 4, off: 5};
const PROBLEM = ['stuck', 'failed', 'late'];
const WINP = () => platform === 'win32', SCHED = () => WINP() ? 'Task Scheduler' : 'launchd';
const KIND = {task: 'task', launchd: '', skill: 'skill', agent: 'agent'};

let upd = null;
let notifCfg = {enabled: true, failed: true, stuck: true, late: false, recovered: false, muted: []}, alertList = [], lastAlertTs = null;
let platform = '', agents = [], notes = {}, strips = {}, historySince = null, lastUpd = Date.now(), online = true;
let spriteCfg = {enabled: false}, still = {};
let view = 'overview', sel = null, tab = 'analytics', fil = 'all', q = '', sortK = 'status', sortD = 1, range = 86400;
let offOpen = {overview: false, agents: false, timeline: false}, openSkill = null;
const chats = {};

// ---------------------------------------------------------------- plumbing
async function api(path, body) {
  const r = await fetch(path, {method: body ? 'POST' : 'GET',
    headers: {'X-Token': TOKEN, ...(body ? {'Content-Type': 'application/json'} : {})}, body: body ? JSON.stringify(body) : undefined});
  if (r.status === 403) { document.body.innerHTML = '<p style="padding:40px;color:#888">Access denied. Open the app or the link the server prints; it carries the token.</p>'; throw new Error('403'); }
  return r.json();
}
function toast(m) { const t = $('#toast'); t.textContent = m; t.classList.add('on'); clearTimeout(toast.t); toast.t = setTimeout(() => t.classList.remove('on'), 3000); }
const dur = s => s == null ? '—' : (s = Math.round(s), s < 90 ? s + 's' : s < 5400 ? Math.round(s / 60) + ' min' : s < 129600 ? (s / 3600).toFixed(1) + ' h' : (s / 86400).toFixed(1) + ' d');
const mins = m => m == null ? '—' : m < 1 ? 'now' : m < 90 ? Math.round(m) + ' min' : m < 2880 ? Math.round(m / 60) + ' h' : Math.round(m / 1440) + ' d';
const hhmm = t => new Date(t * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
const dtm = t => new Date(t * 1000).toLocaleString([], {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'});
const get = id => agents.find(a => a.id === id);
const fleet = () => agents.filter(a => a.kind !== 'skill');
const probs = () => agents.filter(a => PROBLEM.includes(a.status));
const lastMin = a => a.last_activity ? Math.max(0, (Date.now() - new Date(a.last_activity)) / 60000) : null;
const agoText = m => m == null ? '—' : m < 1 ? 'just now' : mins(m) + ' ago';
const nextMin = a => a.next_run ? (new Date(a.next_run) - Date.now()) / 60000 : null;
const strip = s => `<div class="strip">${(s || '').split('').map(c => `<b style="background:${SCOL[c] || SCOL.u}"></b>`).join('')}</div>`;
const tag = a => KIND[a.kind] ? `<span class="sub" style="font-size:11px">${KIND[a.kind]}</span>` : '';
const noteOf = id => notes[id] || '';
let noteTimer = {};
function setNote(id, text) {
  notes[id] = text; if (!text.trim()) delete notes[id];
  clearTimeout(noteTimer[id]); noteTimer[id] = setTimeout(() => api('/api/notes', {id, text}), 350);
}


// ---------------------------------------------------------------- sprites (optional, off by default)
// Each agent gets a Pokémon from its id, and its state follows the agent:
//   fine or running -> hops, slower the lower its HP        late -> paralysed: hops at half that speed, pulses yellow, sparks now and then
//   failed or stuck -> fainted: still and red               quiet day (off hours) and fine -> asleep: still, with floating z's
function dexOf(id) { let h = 5381; for (const ch of String(id)) h = ((h * 33) ^ ch.charCodeAt(0)) >>> 0; return 1 + h % 151; }
function quietNow() {
  const d = new Date(), iso = d.toLocaleDateString('en-CA'), day = ['sun', 'mon', 'tue', 'wed', 'thu', 'fri', 'sat'][d.getDay()];
  return quietCfg.days.includes(day) || quietCfg.dates.some(x => { const [lo, hi] = x.split('..'); return iso >= lo && iso <= (hi || lo); });
}
function spState(a) { return a.status === 'failed' || a.status === 'stuck' ? 'faint' : a.status === 'late' ? 'para' : a.status === 'ok' && quietNow() ? 'sleep' : 'hop'; }
const BOLT = '<svg viewBox="0 0 10 16" aria-hidden="true"><path d="M6 0 0 9h4l-1 7 7-10H6z"/></svg>';
function spr(a, big) {
  if (!spriteCfg.enabled || a.status === 'off') return '';
  const n = dexOf(a.id), st = spState(a), froze = st === 'faint' || st === 'sleep';
  const hp = Math.max(hpOf(a), 10) / 100, speed = st === 'para' ? Math.max(hpOf(a) / 200, 0.02) : hp;   // paralysed: half the HP speed, never below 2%
  const src = froze && still[n] ? still[n] : `/api/sprite?n=${n}&t=${encodeURIComponent(TOKEN)}`;
  const extra = st === 'para' ? `<i class="bolt b1">${BOLT}</i><i class="bolt b2">${BOLT}</i><i class="bolt b3">${BOLT}</i>` : st === 'sleep' ? '<i class="zz z1">z</i><i class="zz z2">z</i>' : '';
  return `<span class="sw${big ? ' big' : ''}"><img class="spr ${st}" style="--hop:${(0.7 / speed).toFixed(2)}s" src="${src}" alt="" ${froze && !still[n] ? `data-still="${n}"` : ''}>${extra}</span>`;
}
// HP is the share of the last 24 hours that went well: healthy or running hours over hours with data. No history yet: full if fine now, empty if not.
function hpOf(a) {
  const c = [...(a.strip || '')].filter(x => x !== 'u'), good = c.filter(x => x === 'g' || x === 'r').length;
  return c.length ? Math.round(100 * good / c.length) : PROBLEM.includes(a.status) ? 0 : 100;
}
function hp(a) {
  if (!spriteCfg.enabled || a.status === 'off') return '';
  const v = hpOf(a), col = v > 50 ? 'var(--ok)' : v > 20 ? 'var(--late)' : 'var(--bad)';
  return `<span class="hp" title="Health: ${v}% of the last 24 h went well"><i>HP</i><span class="hpt"><span style="width:${v}%;background:${col}"></span></span><em>${v}%</em></span>`;
}
// A GIF can't be paused, so a stopped agent shows the first frame as a still picture.
document.addEventListener('load', e => {
  const i = e.target; if (!(i instanceof HTMLImageElement) || !i.dataset.still) return;
  const n = i.dataset.still; i.removeAttribute('data-still');
  try { const c = document.createElement('canvas'); c.width = i.naturalWidth; c.height = i.naturalHeight; c.getContext('2d').drawImage(i, 0, 0); still[n] = c.toDataURL('image/png'); i.src = still[n]; } catch (err) {}
}, true);
document.addEventListener('error', e => { if (e.target instanceof HTMLImageElement && e.target.classList.contains('spr')) e.target.style.display = 'none'; }, true);
function drawSprites() {
  const el = $('#sprites'); if (!el) return;
  el.innerHTML = `<div class="lab" style="margin-top:18px">Pokémon</div>
    <p class="sub" style="max-width:640px;margin:0 0 6px;font-size:12px">Give each agent a pixel-art Pokémon. It hops while the agent is fine and stands still with a red tint when the agent is late, failed or stuck. The first time one is needed, the app downloads that one animated GIF from the public PokeAPI sprites repository on GitHub and keeps it in <code>~/.agent-dashboard/sprites</code>. Nothing is sent about your agents. You can also put your own GIFs there, named by Pokédex number (<code>25.gif</code>).</p>
    <label style="display:inline-flex;gap:6px;align-items:center;font-size:13px"><input type="checkbox" id="spron" ${spriteCfg.enabled ? 'checked' : ''}>Show a Pokémon next to each agent</label>`;
  $('#spron').onchange = async e => { spriteCfg = await api('/api/sprites', {enabled: e.target.checked}); render(); };
}

// ---------------------------------------------------------------- loading
function normalize(a) {
  return {...a, sched: a.schedule, int: (a.interval_secs || 0) / 60, skills: (a.skills || []).map(k => ({n: k.name, v: k.version})), strip: strips[a.id] || 'u'.repeat(24)};
}
async function load() {
  try {
    const d = await api('/api/agents');
    online = true; platform = d.platform || platform; notes = d.notes || {}; strips = d.strips || {}; historySince = d.history_since;
    agents = d.agents.map(normalize); lastUpd = Date.now();
  } catch (e) { if (String(e).includes('403')) return; online = false; renderStatus(); return; }
  try { upd = await api('/api/update'); } catch (e) {}
  try { spriteCfg = await api('/api/sprites'); } catch (e) {}
  try { quietCfg = await api('/api/quiet'); } catch (e) {}
  try { const n = await api('/api/notifications'); notifCfg = n.settings; alertList = n.alerts; checkAlerts(); } catch (e) {}
  const busy = document.querySelector('.modal') || ['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName);
  if (busy) { renderChrome(true); return; }
  render();
}
function checkAlerts() {
  const top = alertList.length ? alertList[0].ts : 0;
  if (lastAlertTs === null) { lastAlertTs = top; return; }
  // The system notification is the main signal. Show an in-app toast only if it couldn't be delivered.
  alertList.filter(a => a.ts > lastAlertTs && !a.delivered).forEach(a => toast(a.type === 'recovered' ? a.name + ' recovered' : a.name + ': ' + a.status + '. ' + a.reason));
  lastAlertTs = Math.max(lastAlertTs, top);
}
function renderStatus() {
  const s = Math.round((Date.now() - lastUpd) / 1000);
  $('#conn').innerHTML = `<span class="dot sdot ${online ? 'bg-ok' : 'bg-failed'}"></span>${online ? 'Connected' : 'Disconnected'}`;
  $('#upd').innerHTML = 'Last update ' + s + 's ago' + (upd && upd.available ? ' · <a href="#" id="updlink" style="color:var(--accent)">Update available: v' + esc(upd.latest) + '</a>' : '') + (upd ? ' · v' + esc(upd.current) : '');
  const ul = $('#updlink'); if (ul) ul.onclick = e => { e.preventDefault(); view = 'settings'; render(); };
}

// ---------------------------------------------------------------- chrome
function renderChrome(metersOnly) {
  const f = fleet().filter(a => a.status !== 'off'), bad = probs().length, good = f.filter(a => ['ok', 'running'].includes(a.status)).length;
  $('#m-up').textContent = f.length ? good + ' of ' + f.length : '—'; $('#m-up').className = bad ? 'c-late' : 'c-ok';
  $('#m-prob').textContent = bad; $('#m-prob').className = bad ? 'c-failed' : 'c-ok';
  $('#m-off').textContent = agents.filter(a => a.status === 'off').length;
  if (metersOnly) return;
  const items = [['overview', 'grid', 'Agents'], ['timeline', 'timeline', 'Timeline'], ['skills', 'layers', 'Skills'], ['settings', 'settings', 'Settings']];
  $('#rail').innerHTML = items.map(([k, ic, t]) => `<button class="${view === k ? 'on' : ''}" data-v="${k}" data-tip="${t}" aria-label="${t}">${I[ic]}${k === 'overview' && bad ? `<span class="badge">${bad}</span>` : ''}</button>`).join('');
  $('#rail').querySelectorAll('button').forEach(b => b.onclick = () => { view = b.dataset.v; render(); });
}
function render() {
  renderChrome(); renderStatus();
  const c = $('#content'), st = c.scrollTop;
  ({overview, timeline: timelineView, skills: skillsView, settings: settingsView})[view](c);
  c.scrollTop = st;
  if (sel) renderPanel();
}

// ---------------------------------------------------------------- overview
function overview(c) {
  const f = fleet(), ps = probs();
  const live = f.filter(a => a.status !== 'off'), off = f.filter(a => a.status === 'off').length;
  const counts = {all: live.length, problems: ps.filter(a => a.kind !== 'skill').length, running: f.filter(a => a.status === 'running').length, ok: f.filter(a => a.status === 'ok').length, off};
  const cards = fil === 'all' && !q && ps.length;
  const list = live.filter(a => (fil === 'all' || (fil === 'problems' ? PROBLEM.includes(a.status) : a.status === fil)) && (!q || a.name.toLowerCase().includes(q.toLowerCase())) && !(cards && ps.includes(a)));
  const key = {status: a => ORDER[a.status], name: a => a.name.toLowerCase(), last: a => lastMin(a) ?? 1e9}[sortK];
  list.sort((a, b) => (key(a) > key(b) ? 1 : key(a) < key(b) ? -1 : 0) * sortD);
  const arrow = k => sortK === k ? (sortD > 0 ? ' ↑' : ' ↓') : '';
  const t = list.length && fil !== 'off'
    ? table(list).replace('<th style="width:100px">Status</th>', `<th class="s" data-k="status" style="width:100px">Status${arrow('status')}</th>`).replace('<th>Agent</th>', `<th class="s" data-k="name">Agent${arrow('name')}</th>`).replace('<th>Last activity</th>', `<th class="s" data-k="last">Last activity${arrow('last')}</th>`)
    : (fil === 'off' || cards ? '' : '<div class="sub" style="padding:30px;text-align:center">No agents match.</div>');
  const fine = live.filter(a => !PROBLEM.includes(a.status)).length;
  c.innerHTML = `<div class="row" style="align-items:baseline;gap:12px"><h2>${ps.length ? ps.length + ' need' + (ps.length === 1 ? 's' : '') + ' attention' : 'Everything is healthy'}</h2><span class="sub">${fine} fine · ${off} off</span><span style="margin-left:auto"></span><input class="q" id="q" placeholder="Filter agents…  /" value="${esc(q)}"></div>
  ${cards ? ps.map(a => `<div class="card ${a.status === 'late' ? 'late' : ''}" data-id="${esc(a.id)}"><div class="row">${spr(a, 1)}<b style="font-size:14px">${esc(a.name)}</b><span class="c-${a.status}" style="font-size:12px;font-weight:600">${SC[a.status].toUpperCase()}</span>${tag(a)}<span class="sub" style="margin-left:auto;font-size:12px">${esc(a.sched)}</span></div>
    <div style="margin:5px 0 9px;color:var(--ink2)">${esc(a.reason)}</div>${hp(a) ? `<div style="margin-bottom:8px">${hp(a)}</div>` : ''}${strip(a.strip)}
    <div class="row" style="margin-top:10px"><button class="btn pri" data-diag="${esc(a.id)}">${I.sparkles} Diagnose with Claude</button><button class="btn" data-logs="${esc(a.id)}">Logs</button><button class="btn" data-more="${esc(a.id)}" aria-label="More actions">${I.dots}</button></div></div>`).join('') : ''}
  <div class="chips">${[['all', 'All'], ['problems', 'Problems'], ['running', 'Running'], ['ok', 'Healthy'], ['off', 'Off']].map(([k, l]) => `<button class="chip ${fil === k ? 'on' : ''}" data-f="${k}">${l} ${counts[k]}</button>`).join('')}</div>${t}${['all', 'off'].includes(fil) ? offBlock('overview', fil === 'off') : ''}`;
  c.querySelectorAll('.chip').forEach(b => b.onclick = () => { fil = b.dataset.f; render(); });
  $('#q').oninput = e => { q = e.target.value; const p = e.target.selectionStart; render(); $('#q').focus(); $('#q').setSelectionRange(p, p); };
  c.querySelectorAll('th.s').forEach(h => h.onclick = () => { sortD = sortK === h.dataset.k ? -sortD : 1; sortK = h.dataset.k; render(); });
  wire(c); wireOff(c, fil === 'off');
}
function table(list) {
  return `<table class="agt"><tr>${spriteCfg.enabled ? '<th style="width:128px">Pokémon</th>' : ''}<th style="width:100px">Status</th><th>Agent</th><th>Schedule</th><th>Last activity</th><th>Next</th><th style="width:110px">Last 24 h</th><th>Ver.</th><th style="width:150px"></th></tr>${list.map(a => `<tr class="r ${sel === a.id ? 'sel' : ''}" data-id="${esc(a.id)}">${spriteCfg.enabled ? `<td class="pk">${spr(a)}${hp(a)}</td>` : ''}<td><span class="dot sdot bg-${a.status}"></span><span class="c-${a.status}">${SC[a.status]}</span></td><td style="color:var(--ink)">${esc(a.name)} ${tag(a)}</td><td>${esc(a.sched)}</td><td>${a.pid && a.running_secs != null ? 'running ' + dur(a.running_secs) : agoText(lastMin(a))}</td><td>${a.next_run && nextMin(a) > 0 ? 'in ' + mins(nextMin(a)) : '—'}</td><td>${strip(a.strip)}</td><td>${a.version ? esc(a.version) : '—'}</td><td>${rowActs(a)}</td></tr>`).join('')}</table>`;
}
function rowActs(a) {
  if (a.kind !== 'launchd') return `<div class="acts"><button class="btn" data-diag="${esc(a.id)}">Diagnose</button></div>`;
  return `<div class="acts"><button class="btn" data-act="run" data-id="${esc(a.id)}">Run</button><button class="btn" data-more="${esc(a.id)}" aria-label="More actions">${I.dots}</button></div>`;
}

// ---------------------------------------------------------------- off section and notes
function offBlock(key, force) {
  const offs = agents.filter(a => a.status === 'off' && a.kind !== 'skill' && (!q || a.name.toLowerCase().includes(q.toLowerCase())));
  if (!offs.length) return '';
  const open = force || offOpen[key], missing = offs.filter(a => !noteOf(a.id).trim()).length;
  return `<button class="offhead ${open ? 'open' : ''}" data-off="${key}" aria-expanded="${open}"><span class="ch">▸</span><b style="font-weight:600">Off (${offs.length})</b>${open ? '' : `<span class="sum">${offs.map(a => esc(a.name)).join(' · ')}</span>`}${missing ? `<span class="nudge">${missing} without a note</span>` : ''}</button>` +
    (open ? offs.map(a => `<div class="offrow" data-id="${esc(a.id)}"><div class="nm"><span class="dot sdot bg-off"></span>${esc(a.name)} ${tag(a)}</div><input class="note" data-note="${esc(a.id)}" placeholder="Why is this off? Add a note" value="${esc(noteOf(a.id))}" aria-label="Why ${esc(a.name)} is off"><div>${a.kind === 'launchd' ? `<button class="btn" data-act="turn_on" data-id="${esc(a.id)}">Turn on</button>` : '<span class="sub" style="font-size:11px">Claude app</span>'}</div></div>`).join('') : '');
}
function wireOff(root, force) {
  root.querySelectorAll('[data-off]').forEach(b => b.onclick = () => { if (force) return; offOpen[b.dataset.off] = !offOpen[b.dataset.off]; render(); });
  root.querySelectorAll('input[data-note]').forEach(i => { i.onclick = e => e.stopPropagation(); i.oninput = () => setNote(i.dataset.note, i.value); });
  root.querySelectorAll('.offrow').forEach(r => r.onclick = () => open(r.dataset.id, 'analytics'));
  root.querySelectorAll('.offrow [data-act]').forEach(b => b.onclick = e => { e.stopPropagation(); act(b.dataset.id, b.dataset.act); });
}

// ---------------------------------------------------------------- timeline
async function timelineView(c) {
  c.innerHTML = `<div class="row"><h2>Timeline</h2><span style="margin-left:auto" class="seg">${[[3600, '1 h'], [21600, '6 h'], [86400, '24 h'], [604800, '7 d']].map(([r, l]) => `<button class="${range === r ? 'on' : ''}" data-r="${r}">${l}</button>`).join('')}</span></div><div class="sub" style="margin-top:12px">Loading…</div>`;
  c.querySelectorAll('[data-r]').forEach(b => b.onclick = () => { range = +b.dataset.r; render(); });
  const d = await api('/api/timeline?range=' + range);
  if (view !== 'timeline') return;
  const span = d.now - d.start, X = t => Math.max(0, Math.min(100, 100 * (t - d.start) / span));
  const SEGC = {ok: 'var(--ok)', running: 'var(--run)', late: 'var(--late)', failed: 'var(--bad)', stuck: 'var(--bad)', off: 'var(--line)', unknown: 'transparent'};
  const lane = a => {
    const tl = d.agents[a.id] || {segments: [], runs: []};
    const segs = tl.segments.map(s => `<i class="sg" style="left:${X(s.start)}%;width:${Math.max(.2, X(s.end) - X(s.start))}%;background:${SEGC[s.status]};opacity:${a.int || s.status !== 'running' ? .28 : .5}" data-tip="${s.status}: ${hhmm(s.start)}–${hhmm(s.end)} (${dur(s.end - s.start)})"></i>`).join('');
    const runs = (a.sched === 'Always on' ? [] : tl.runs).map(r => { const w = r.duration ? Math.max(.3, 100 * r.duration / span) : 0, left = X(r.end - (r.duration || 0)), over = a.int && r.duration && r.duration / 60 > a.int;
      return `<i style="left:${left}%;width:${w || .25}%;min-width:3px;background:${over ? 'var(--over)' : 'var(--ok)'}" data-tip="${esc(a.name)}: ${r.duration ? 'ran ' + dur(r.duration) : 'short run'}${over ? ' (overran its interval)' : ''}, ended ${hhmm(r.end)}"></i>`; }).join('');
    return `<div class="lane" data-id="${esc(a.id)}"><div class="nm"><span class="dot bg-${a.status}"></span>${esc(a.name)}</div><div class="tr">${segs}${runs}</div></div>`;
  };
  const live = fleet().filter(a => a.status !== 'off'), offs = agents.filter(a => a.status === 'off' && a.kind !== 'skill');
  const ticks = Array.from({length: 7}, (_, i) => { const t = d.start + span * i / 6; return `<span>${range > 172800 ? new Date(t * 1000).toLocaleDateString([], {month: 'short', day: 'numeric'}) : hhmm(t)}</span>`; }).join('');
  c.innerHTML = `<div class="row"><h2>Timeline</h2><span style="margin-left:auto" class="seg">${[[3600, '1 h'], [21600, '6 h'], [86400, '24 h'], [604800, '7 d']].map(([r, l]) => `<button class="${range === r ? 'on' : ''}" data-r="${r}">${l}</button>`).join('')}</span></div>
  <div style="position:relative;margin-top:12px"><div class="axis">${ticks}</div>${live.map(lane).join('')}${offs.length ? `<button class="offhead ${offOpen.timeline ? 'open' : ''}" data-off="timeline" style="margin-top:0;padding-left:10px"><span class="ch">▸</span><b style="font-weight:600">Off (${offs.length})</b>${offOpen.timeline ? '' : `<span class="sum">${offs.map(a => esc(a.name)).join(' · ')}</span>`}</button>` + (offOpen.timeline ? offs.map(a => `<div class="lane" data-id="${esc(a.id)}"><div class="nm"><span class="dot bg-off"></span>${esc(a.name)}</div><div class="tr"><span class="sub" style="position:absolute;left:8px;top:11px;font-size:12px;white-space:nowrap">${esc(noteOf(a.id) || 'Off. No note.')}</span></div></div>`).join('') : '') : ''}<div class="now" style="left:calc(180px + (100% - 180px))"></div></div>
  <div class="legend"><span><i style="background:var(--ok)"></i>Run inside its interval</span><span><i style="background:var(--over)"></i>Run longer than its interval</span><span><i style="background:var(--ok);opacity:.28"></i>Healthy</span><span><i style="background:var(--bad);opacity:.4"></i>Failed or stuck</span><span class="sub">${d.history_since ? 'History starts ' + dtm(d.history_since) + '; earlier time is blank.' : 'No history yet.'} Runs under 30 s show as ticks.</span></div>`;
  c.querySelectorAll('[data-r]').forEach(b => b.onclick = () => { range = +b.dataset.r; render(); });
  c.querySelectorAll('.lane').forEach(l => l.onclick = () => open(l.dataset.id));
  c.querySelectorAll('[data-off]').forEach(b => b.onclick = () => { offOpen.timeline = !offOpen.timeline; render(); });
}

// ---------------------------------------------------------------- skills
function skillsView(c) {
  const sk = agents.filter(a => a.kind === 'skill');
  c.innerHTML = `<div class="row"><h2>Skills</h2><span class="sub">${sk.length} registered</span><span style="margin-left:auto"></span><button class="btn pri" data-add="skill">+ Add a skill</button></div>
  <p class="sub" style="margin:6px 0 10px;max-width:640px">Skills appear here when you add them or when a Claude session registers one it built. Health for a skill means its folder still exists.</p>
  ${sk.length ? `<table><tr><th>Skill</th><th>Version</th><th>Used by</th><th>Added</th><th></th></tr>${sk.map(k => { const u = k.used_by || []; return `<tr class="r" data-sk="${esc(k.id)}"><td style="color:var(--ink)"><span class="dot sdot bg-${k.status}"></span>${esc(k.name)}${isNew(k) ? ' <span class="tagn">new</span>' : ''}</td><td>${k.version ? 'v' + esc(k.version) : '—'}</td><td>${u.length ? u.length + ' agent' + (u.length > 1 ? 's' : '') : 'None yet'}</td><td>by ${k.registered_by === 'claude' ? 'Claude' : 'you'}</td><td style="text-align:right"><span class="sub">${openSkill === k.id ? '▾' : '▸'}</span></td></tr>${openSkill === k.id ? `<tr><td colspan="5" style="padding:8px 8px 14px 22px;white-space:normal"><div class="c-${k.status}" style="margin-bottom:6px;font-size:12px">${esc(k.reason)}</div><div class="sub" style="margin-bottom:6px">${esc(k.description || 'No description.')}</div><div style="font:11px ui-monospace,Menlo,Consolas,monospace;color:var(--dim);margin-bottom:8px;word-break:break-all">${esc(k.skill)}</div><input class="note" style="border-color:var(--line);max-width:420px" data-sknote="${esc(k.id)}" placeholder="Add a note" value="${esc(noteOf(k.id))}"> <button class="btn dng" data-skrm="${esc(k.id)}">Remove from dashboard</button></td></tr>` : ''}`; }).join('')}</table>` : '<div class="sub" style="padding:30px;text-align:center">No skills yet. Add one, or let a Claude session register it when it builds one.</div>'}`;
  c.querySelectorAll('tr[data-sk]').forEach(r => r.onclick = () => { openSkill = openSkill === r.dataset.sk ? null : r.dataset.sk; render(); });
  c.querySelectorAll('[data-sknote]').forEach(i => { i.onclick = e => e.stopPropagation(); i.oninput = () => setNote(i.dataset.sknote, i.value); });
  c.querySelectorAll('[data-skrm]').forEach(b => b.onclick = e => { e.stopPropagation(); unregister(b.dataset.skrm); });
  c.querySelectorAll('[data-add]').forEach(b => b.onclick = () => addDialog(b.dataset.add));
}
const isNew = a => a.registered && (Date.now() - new Date(a.registered)) < 24 * 3600e3;
function unregister(id) {
  const a = get(id);
  modal(`Remove ${a.name} from the dashboard? The ${a.kind} itself isn't deleted.`, async () => { const r = await api('/api/unregister', {id}); toast(r.message); if (sel === id) close(); load(); });
}

// ---------------------------------------------------------------- settings
function settingsView(c) {
  const l = agents.filter(a => a.kind === 'launchd');
  c.innerHTML = `<h2>Settings</h2><div id="updbox"></div><div id="quiet"></div><div id="sprites"></div><div id="notif"></div><div class="lab" style="margin-top:22px">Timing checks</div><p class="sub" style="max-width:640px;margin:6px 0 12px">A heartbeat is a file an agent updates on each run. With one, the dashboard can tell when a run is late. Without one, ${WINP() ? 'it uses the last run time from Task Scheduler' : 'it only checks the state launchd reports'}.</p>
  <table><tr><th>Agent</th><th>Heartbeat file</th><th>Stuck after</th><th>Sends email</th><th></th></tr>${l.map(a => `<tr class="r" data-id="${esc(a.id)}"><td style="color:var(--ink)">${esc(a.name)}</td><td style="font:12px ui-monospace,Menlo,Consolas,monospace;color:${a.heartbeat.length ? 'var(--ink2)' : 'var(--late)'}">${a.heartbeat.length ? esc(a.heartbeat.join(', ')) : 'Not set'}</td><td>${a.interval_secs ? 'Default (2× interval)' : 'Never (always on)'}</td><td>${a.sends_email ? 'Yes' : 'No'}</td><td style="text-align:right"><button class="btn" data-set="${esc(a.id)}">Edit</button></td></tr>`).join('')}</table>
  <div class="lab" style="margin-top:22px">Where things are stored</div><dl><dt>Settings</dt><dd>~/.agent-dashboard/config.json</dd><dt>Registry</dt><dd>~/.agent-dashboard/registry.json</dd><dt>Notes</dt><dd>~/.agent-dashboard/notes.json</dd><dt>History</dt><dd>~/.agent-dashboard/history.db (30 days)</dd></dl>`;
  drawNotif(); drawUpdate(); loadQuiet(); drawSprites();
  c.querySelectorAll('[data-set]').forEach(b => b.onclick = e => { e.stopPropagation(); open(b.dataset.set, 'details'); });
  c.querySelectorAll('tr.r').forEach(r => r.onclick = () => open(r.dataset.id, 'details'));
}

// Quiet days: weekdays and dates when nobody is at the computer, so runs due then aren't counted as missed.
let quietCfg = {days: [], dates: []};
async function loadQuiet() { try { quietCfg = await api('/api/quiet'); } catch (e) {} drawQuiet(); }
async function saveQuiet(next) {
  const r = await api('/api/quiet', next);
  if (r.ok) { quietCfg = r.quiet; await load(); }   // load() refreshes the "late" flags
  drawQuiet(); const m = $('#qmsg'); if (m) m.textContent = r.ok ? 'Saved.' : r.message;
}
function drawQuiet() {
  const el = $('#quiet'); if (!el) return;
  const names = {mon: 'Mon', tue: 'Tue', wed: 'Wed', thu: 'Thu', fri: 'Fri', sat: 'Sat', sun: 'Sun'};
  const days = Object.keys(names).map(d => `<label style="display:inline-flex;gap:6px;align-items:center;margin-right:14px;font-size:13px"><input type="checkbox" data-qd="${d}" ${quietCfg.days.includes(d) ? 'checked' : ''}>${names[d]}</label>`).join('');
  const dates = quietCfg.dates.map((d, i) => `<span class="chip" style="display:inline-flex;gap:6px;align-items:center;margin:2px 6px 2px 0;padding:2px 8px;border:1px solid var(--line);border-radius:10px;font-size:12px">${esc(d.replace('..', ' to '))}<a href="#" data-qx="${i}" title="Remove" style="color:var(--mute);text-decoration:none">×</a></span>`).join('') || '<span class="sub" style="font-size:12px">No dates yet.</span>';
  el.innerHTML = `<div class="lab" style="margin-top:18px">Quiet days</div>
    <p class="sub" style="max-width:640px;margin:0 0 6px;font-size:12px">Days nobody is at the computer. A run due on a quiet day isn't counted as missed, and quiet days don't count toward an agent being late. An agent with its own <code>quiet</code> setting in <code>config.json</code> overrides this.</p>
    <div style="margin:6px 0">${days}</div>
    <div style="margin:6px 0">${dates}</div>
    <div style="margin:8px 0;display:flex;gap:8px;align-items:center;flex-wrap:wrap"><label class="sub" style="font-size:12px">From <input type="date" id="qfrom"></label><label class="sub" style="font-size:12px">To (optional) <input type="date" id="qto"></label><button class="btn" id="qadd">Add dates</button><span class="sub" id="qmsg" style="font-size:12px"></span></div>`;
  el.querySelectorAll('[data-qd]').forEach(i => i.onchange = () => saveQuiet({days: [...el.querySelectorAll('[data-qd]')].filter(x => x.checked).map(x => x.dataset.qd), dates: quietCfg.dates}));
  el.querySelectorAll('[data-qx]').forEach(a => a.onclick = e => { e.preventDefault(); saveQuiet({days: quietCfg.days, dates: quietCfg.dates.filter((_, i) => i !== +a.dataset.qx)}); });
  $('#qadd').onclick = () => {
    const f = $('#qfrom').value, t = $('#qto').value;
    if (!f) { $('#qmsg').textContent = 'Pick a start date.'; return; }
    saveQuiet({days: quietCfg.days, dates: [...quietCfg.dates, t && t !== f ? f + '..' + t : f]});
  };
}
function drawUpdate() {
  const el = $('#updbox'); if (!el || !upd) return;
  const note = upd.notes ? `<div class="sub" style="white-space:pre-wrap;max-width:640px;font-size:12px;margin:4px 0 8px">${esc(upd.notes)}</div>` : '';
  const body = upd.available
    ? `<p style="margin:6px 0">Version <b>${esc(upd.latest)}</b> is available. You have ${esc(upd.current)}.</p>${note}${upd.can_install ? '<button class="btn pri" id="updgo">Update and restart</button>' : '<span class="sub">This copy cannot update itself. Download the new version from the releases page' + (upd.page ? ': ' + esc(upd.page) : '.') + '</span>'}`
    : `<p class="sub" style="margin:6px 0">${upd.enabled ? (upd.error ? esc(upd.error) : 'You have the newest version.') : 'Update checks are off.'}</p>`;
  el.innerHTML = `<div class="lab" style="margin-top:6px">Updates</div><p class="sub" style="margin:0;font-size:12px">Version ${esc(upd.current)}</p>${upd.enabled ? '<p class="sub" style="margin:2px 0 0;font-size:12px">Checks GitHub about every six hours. It sends no information about you.</p>' : ''}${body}${upd.enabled ? '<div style="margin:8px 0"><button class="btn" id="updchk">Check for updates</button> <span class="sub" id="updmsg" style="font-size:12px"></span></div>' : ''}`;
  const chk = $('#updchk'); if (chk) chk.onclick = async () => { $('#updmsg').textContent = 'Checking…'; upd = await api('/api/update/check', {}); drawUpdate(); renderStatus(); };
  const go = $('#updgo'); if (go) go.onclick = async () => {
    go.disabled = true; $('#updmsg') || go.insertAdjacentHTML('afterend', ' <span class="sub" id="updmsg" style="font-size:12px"></span>');
    $('#updmsg').textContent = 'Downloading and checking the update…';
    const r = await api('/api/update/install', {}); $('#updmsg').textContent = r.message; if (!r.ok) go.disabled = false;
  };
}
function drawNotif() {
  const el = $('#notif'); if (!el) return; const n = notifCfg;
  const box = (k, label, hint) => `<label style="display:flex;gap:8px;align-items:flex-start;margin:6px 0;font-size:13px"><input type="checkbox" data-n="${k}" ${n[k] ? 'checked' : ''} ${k !== 'enabled' && !n.enabled ? 'disabled' : ''}><span>${label}<br><span class="sub" style="font-size:11px">${hint}</span></span></label>`;
  el.innerHTML = `<div class="lab" style="margin-top:18px">Notifications</div><p class="sub" style="max-width:640px;margin:0 0 6px;font-size:12px">The dashboard sends a desktop notification once per incident, after a problem shows up in two checks in a row. It works while this window is closed, as long as the background server is running.</p>
  ${box('enabled', 'Send notifications', 'Master switch.')}${box('failed', 'An agent failed', 'The last run exited with an error, or an always-on agent stopped.')}${box('stuck', 'An agent is stuck', 'A run has gone on far longer than expected.')}${box('late', 'An agent is late', 'Off by default. A scheduled run didn\'t happen when expected.')}${box('recovered', 'An agent recovered', 'It\'s healthy again after an alert.')}
  <div style="margin:8px 0"><button class="btn" id="ntest">Send a test notification</button> <span class="sub" id="nmsg" style="font-size:12px"></span></div>
  <div class="lab">Recent alerts</div>${alertList.length ? `<table><tr><th>When</th><th>Agent</th><th>What</th><th>Detail</th></tr>${alertList.slice(0, 15).map(a => `<tr class="r" data-id="${esc(a.id)}"><td>${dtm(a.ts)}</td><td style="color:var(--ink)">${esc(a.name)}</td><td class="c-${a.type === 'recovered' ? 'ok' : a.status}">${a.type === 'recovered' ? 'Recovered' : esc(a.status)}</td><td style="white-space:normal">${esc(a.reason)}</td></tr>`).join('')}</table>` : '<div class="sub" style="font-size:12px">No alerts yet.</div>'}`;
  el.querySelectorAll('[data-n]').forEach(i => i.onchange = async () => { const r = await api('/api/notifications', {[i.dataset.n]: i.checked}); notifCfg = r.settings; drawNotif(); });
  $('#ntest').onclick = async () => { $('#nmsg').textContent = 'Sending…'; const r = await api('/api/notifications/test', {}); $('#nmsg').textContent = r.message; };
  el.querySelectorAll('tr.r').forEach(r => r.onclick = () => get(r.dataset.id) && open(r.dataset.id, 'analytics'));
}

// ---------------------------------------------------------------- panel
function open(id, t) { sel = id; tab = t || tab; $('#panel').classList.add('on'); $('#scrim').classList.add('on'); render(); }
function close() { sel = null; $('#panel').classList.remove('on'); $('#scrim').classList.remove('on'); render(); }
function renderPanel() {
  const a = get(sel), p = $('#panel'); if (!a) { sel = null; p.classList.remove('on'); $('#scrim').classList.remove('on'); return; }
  const st = $('#pb')?.scrollTop || 0;
  const bad = a.status === 'off' ? 'Why it is off' : 'Note';
  p.innerHTML = `<div class="ph"><div class="row">${spr(a, 1)}<b style="font-size:15px">${esc(a.name)}</b>${a.version ? `<span class="sub" style="border:1px solid var(--line);border-radius:4px;padding:0 5px;font-size:11px">v${esc(a.version)}</span>` : ''}<span class="c-${a.status}" style="font-size:11px;font-weight:600">${SC[a.status].toUpperCase()}</span><button class="btn" id="x" style="margin-left:auto" aria-label="Close">Esc</button></div>
  ${a.description ? `<div class="desc">${esc(a.description)}</div>` : ''}<div style="margin:6px 0 4px;color:var(--ink2)">${esc(a.reason)}</div>${a.skills.length ? `<div class="sub" style="font-size:12px">Skills: ${a.skills.map(s => esc(s.n) + (s.v ? ' <b>' + esc(s.v) + '</b>' : '')).join(' · ')}</div>` : ''}
  <div class="lab" style="margin:8px 0 3px">${bad}</div><textarea class="note" id="pnote" rows="2" placeholder="${a.status === 'off' ? 'Add a note so you remember why' : 'Add a note about this agent'}">${esc(noteOf(a.id))}</textarea>
  <div class="row" style="margin:10px 0 0"><button class="btn pri" data-diag="${esc(a.id)}">${I.sparkles} Diagnose with Claude</button>${a.kind === 'launchd' ? (a.status === 'off' ? `<button class="btn" data-act="turn_on" data-id="${esc(a.id)}">Turn on</button>` : `<button class="btn" data-act="run" data-id="${esc(a.id)}">Run now</button><button class="btn" data-more="${esc(a.id)}" aria-label="More actions">${I.dots}</button>`) : a.kind === 'task' ? '<span class="sub" style="font-size:12px">Managed in the Claude app</span>' : `<button class="btn dng" data-unreg="${esc(a.id)}">Remove</button>`}</div>
  <div class="tabs" style="margin-left:-16px;margin-right:-16px;padding:0 12px">${['analytics', 'claude', 'logs', 'details'].map(t => `<button class="tab ${tab === t ? 'on' : ''}" data-t="${t}">${t[0].toUpperCase() + t.slice(1)}</button>`).join('')}</div></div><div class="pb" id="pb"></div>`;
  $('#x').onclick = close; $('#pnote').oninput = e => setNote(a.id, e.target.value);
  p.querySelectorAll('.tab').forEach(b => b.onclick = () => { tab = b.dataset.t; renderPanel(); });
  p.querySelectorAll('[data-unreg]').forEach(b => b.onclick = () => unregister(b.dataset.unreg));
  wire(p);
  ({analytics: pAnalytics, claude: pChat, logs: pLogs, details: pDetails})[tab](a, $('#pb'));
  if (st) requestAnimationFrame(() => { const b = $('#pb'); if (b) b.scrollTop = st; });
}
const SEGC = {ok: 'var(--ok)', running: 'var(--run)', late: 'var(--late)', stuck: 'var(--bad)', failed: 'var(--bad)', off: 'var(--off)', unknown: 'var(--line)'};
async function pAnalytics(a, b) {
  if (a.kind === 'skill') { b.innerHTML = '<div class="sub">Skills don\'t run, so there are no run analytics. See Details for where it lives and what uses it.</div>'; return; }
  const id = a.id; b.innerHTML = '<div class="sub">Loading…</div>';
  const d = await api(`/api/analytics?id=${encodeURIComponent(id)}&range=${range}`);
  if (id !== sel || tab !== 'analytics') return;
  const r = d.runs, p = d.problems;
  const tile = (v, l) => `<div class="tile"><div class="l">${l}</div><div class="v">${v}</div></div>`;
  b.innerHTML = `<div class="row" style="margin-bottom:8px"><span class="sub" style="font-size:12px">${d.history_since ? 'History starts ' + dtm(d.history_since) : 'No history yet'}</span><span class="seg" style="margin-left:auto">${[[3600, '1 h'], [86400, '24 h'], [604800, '7 d'], [2592000, '30 d']].map(([s, l]) => `<button class="${s === range ? 'on' : ''}" data-r="${s}">${l}</button>`).join('')}</span></div>
  <div class="tiles">${tile(d.uptime_pct == null ? '—' : d.uptime_pct + '%', 'Healthy time')}${tile(r.count, 'Runs')}${tile(p.failed + p.stuck + p.late, 'Problems')}${tile(dur(r.avg), 'Average run')}${tile(dur(r.max), 'Longest run')}${tile(dur(r.median_gap), 'Typical gap')}</div>
  <div class="lab">Status over time</div>${aTimeline(d)}
  <div class="lab">Run duration</div>${aRuns(d, a)}
  <div class="lab">CPU (%)</div>${aLine(d.cpu, d, v => v.toFixed(0) + '%')}<div class="lab">Memory (MB)</div>${aLine(d.rss, d, v => v.toFixed(0))}
  <div class="lab">Events</div>${aEvents(d.events)}`;
  b.querySelectorAll('[data-r]').forEach(x => x.onclick = () => { range = +x.dataset.r; pAnalytics(a, b); });
}
const W = 440, PL = 40, PR = 6;
function axisX(d, y) { let s = ''; for (let i = 0; i <= 4; i++) { const t = d.start + (d.now - d.start) * i / 4, x = PL + (W - PL - PR) * i / 4; s += `<text x="${x}" y="${y}" text-anchor="${i === 0 ? 'start' : i === 4 ? 'end' : 'middle'}" fill="var(--dim)" font-size="10">${d.range_secs > 172800 ? new Date(t * 1000).toLocaleDateString([], {month: 'short', day: 'numeric'}) : hhmm(t)}</text>`; } return s; }
function aTimeline(d) {
  if (!d.segments.length) return '<div class="sub">No samples in this range yet.</div>';
  const span = d.now - d.start, sx = t => PL + (W - PL - PR) * Math.max(0, (t - d.start) / span);
  const bars = d.segments.map(s => `<rect x="${sx(s.start)}" y="2" width="${Math.max(1.5, sx(s.end) - sx(s.start))}" height="18" fill="${SEGC[s.status] || SEGC.unknown}" stroke="var(--panel)" stroke-width="1.5" data-tip="${s.status}: ${hhmm(s.start)}–${hhmm(s.end)} (${dur(s.end - s.start)})"/>`).join('');
  return `<svg viewBox="0 0 ${W} 38" width="100%">${bars}${axisX(d, 34)}</svg><div class="legend" style="margin-top:4px">${[...new Set(d.segments.map(s => s.status))].map(s => `<span><i style="background:${SEGC[s]}"></i>${s}</span>`).join('')}</div>`;
}
function aRuns(d, a) {
  const pts = d.run_series; if (!pts.length) return '<div class="sub" style="font-size:12px">No timed runs in this range. Runs under 30 s are counted but not timed.</div>';
  const H = 100, PT = 6, ih = H - PT - 4, span = d.now - d.start, max = Math.max(...pts.map(p => p[1]), a.interval_secs || 0) * 1.12;
  const sy = v => PT + ih - ih * v / max, sx = t => PL + (W - PL - PR) * (t - d.start) / span;
  let s = [0, 1].map(f => `<line x1="${PL}" x2="${W - PR}" y1="${sy(max * f / 1.12)}" y2="${sy(max * f / 1.12)}" stroke="var(--line2)"/><text x="${PL - 5}" y="${sy(max * f / 1.12) + 3}" text-anchor="end" fill="var(--dim)" font-size="10">${dur(max * f / 1.12)}</text>`).join('');
  s += pts.map(p => `<rect x="${sx(p[0]) - 3}" y="${sy(p[1])}" width="6" height="${Math.max(1, ih - (sy(p[1]) - PT))}" rx="2" fill="${a.interval_secs && p[1] > a.interval_secs ? 'var(--late)' : 'var(--accent)'}" data-tip="${dtm(p[0])}: ran ${dur(p[1])}"/>`).join('');
  let note = ''; if (a.interval_secs) { s += `<line x1="${PL}" x2="${W - PR}" y1="${sy(a.interval_secs)}" y2="${sy(a.interval_secs)}" stroke="var(--late)" stroke-dasharray="4 3"/>`; const over = pts.filter(p => p[1] > a.interval_secs).length; note = `<div class="sub" style="font-size:11px">Dashed line: schedule interval (${dur(a.interval_secs)}).${over ? ` ${over} of ${pts.length} runs were longer.` : ''}</div>`; }
  return `<svg viewBox="0 0 ${W} ${H + 14}" width="100%">${s}${axisX(d, H + 10)}</svg>${note}`;
}
function aLine(pts, d, fmt) {
  if (pts.length < 2) return '<div class="sub" style="font-size:12px">Recorded only while the agent is running.</div>';
  const H = 70, PT = 6, ih = H - PT - 4, span = d.now - d.start, max = Math.max(...pts.map(p => p[1]), 1) * 1.12;
  const sy = v => PT + ih - ih * v / max, sx = t => PL + (W - PL - PR) * (t - d.start) / span;
  return `<svg viewBox="0 0 ${W} ${H + 14}" width="100%"><line x1="${PL}" x2="${W - PR}" y1="${sy(0)}" y2="${sy(0)}" stroke="var(--line2)"/><text x="${PL - 5}" y="${sy(max / 1.12) + 3}" text-anchor="end" fill="var(--dim)" font-size="10">${fmt(max / 1.12)}</text><path d="${pts.map((p, i) => (i ? 'L' : 'M') + sx(p[0]).toFixed(1) + ' ' + sy(p[1]).toFixed(1)).join(' ')}" fill="none" stroke="var(--accent)" stroke-width="1.8"/>${pts.map(p => `<circle cx="${sx(p[0])}" cy="${sy(p[1])}" r="5" fill="transparent" data-tip="${hhmm(p[0])}: ${fmt(p[1])}"/>`).join('')}${axisX(d, H + 10)}</svg>`;
}
function aEvents(ev) {
  if (!ev.length) return '<div class="sub" style="font-size:12px">No events in this range.</div>';
  const lab = {run: 'Run', run_start: 'Run started', status: 'Status', action: 'You'};
  return ev.slice(0, 40).map(e => `<div class="ev"><span>${dtm(e.ts)}</span><span><b style="font-weight:600">${lab[e.kind] || esc(e.kind)}</b> ${esc(e.detail)}${e.duration != null ? ' · ' + dur(e.duration) : ''}</span></div>`).join('');
}
async function pLogs(a, b) {
  const id = a.id; b.innerHTML = '<div class="sub">Loading…</div>';
  const d = await api('/api/logs?id=' + encodeURIComponent(id)); if (id !== sel || tab !== 'logs') return;
  b.innerHTML = d.logs?.length ? d.logs.map(l => `<div class="sub" style="font-size:12px;margin:6px 0 4px;word-break:break-all">${esc(l.path)}</div><pre>${esc(l.text || '(empty)')}</pre>`).join('') : `<div class="sub">No log files are set for this agent.${WINP() ? ' Task Scheduler does not keep a task output. To see a log here, add a "logs" list for this task in ~/.agent-dashboard/config.json (see the README).' : ''}</div>`;
}
function pDetails(a, b) {
  const rows = [['Kind', a.kind], ['Schedule', a.sched], ['Version', a.version], ['Skills', a.skills.map(s => s.n + (s.v ? ' ' + s.v : '')).join(', ')], ['Used by', (a.used_by || []).join(', ')], ['Last activity', a.last_activity ? new Date(a.last_activity).toLocaleString() : 'no record'], ['Next run', a.next_run ? new Date(a.next_run).toLocaleString() : ''], ['PID', a.pid], ['Last exit code', WINP() ? (a.last_exit_text || a.last_exit) : a.last_exit], ['Runs (' + SCHED() + ')', a.runs], ['Folder', a.cwd], ['Definition', a.plist || a.skill], ['Command', (a.program || []).join(' ')]];
  b.innerHTML = `<label class="fld"><span>What it does</span><textarea class="note" id="pdesc" rows="3" style="border-color:var(--line);background:var(--card)" placeholder="One or two sentences, so future you knows what this is">${esc(a.description || '')}</textarea></label>` + '<dl>' + rows.filter(r => r[1] != null && r[1] !== '').map(r => `<dt>${r[0]}</dt><dd>${esc(r[1])}</dd>`).join('') + '</dl>' + (a.kind === 'launchd' ? `
  <div class="lab" style="margin-top:18px">Timing check</div><p class="sub" style="font-size:12px;margin:0 0 8px">Name a file this agent updates on each run. The dashboard flags it late when the file goes stale.</p>
  <label class="fld"><span>Heartbeat file</span><input id="hb" value="${esc((a.heartbeat || []).join(', '))}" placeholder="${WINP() ? 'C:\path\to\file or folder' : '/path/to/file or folder'}"></label>
  <label class="fld"><span>Stuck after (seconds, optional)</span><input id="mr" type="number" min="60" placeholder="Default: 2× interval, at least 1 hour"></label>
  <label class="fld"><span>Exit codes that mean OK (optional)</span><input id="okc" value="${esc((a.ok_exit_codes || []).join(', '))}" placeholder="For example 1, if this job exits 1 to report findings"></label>
  <label class="fld"><span>Late after (seconds, optional)</span><input id="la" type="number" min="60" placeholder="Default: 2× interval + 20 min. Sleep time doesn't count."></label>
  <label style="display:flex;gap:8px;align-items:center;margin-bottom:10px;font-size:12px"><input type="checkbox" id="se" ${a.sends_email ? 'checked' : ''}> This agent sends email (ask before Run or Restart)</label>
  <button class="btn pri" id="savecfg">Save</button> <span class="sub" id="cfgmsg" style="font-size:12px"></span>` : '');
  let dt; $('#pdesc').oninput = e => { a.description = e.target.value; clearTimeout(dt); dt = setTimeout(() => api('/api/describe', {id: a.id, text: e.target.value}), 400); };
  const mute = document.createElement('div'); mute.innerHTML = `<label style="display:flex;gap:8px;align-items:center;margin:14px 0 0;font-size:12px"><input type="checkbox" id="nmute" ${notifCfg.muted.includes(a.id) ? '' : 'checked'}> Notify me when this agent has a problem</label>`; b.appendChild(mute);
  $('#nmute').onchange = async e => { const r = await api('/api/notifications', {mute_id: a.id, mute: !e.target.checked}); notifCfg = r.settings; };
  const s = $('#savecfg'); if (s) s.onclick = async () => { const r = await api('/api/config', {id: a.id, heartbeat: $('#hb').value, max_run_secs: $('#mr').value, late_after_secs: $('#la').value, ok_exit_codes: $('#okc').value, sends_email: $('#se').checked}); $('#cfgmsg').textContent = r.message; if (r.ok) load(); };
}

// ---------------------------------------------------------------- Claude chat (streamed)
async function startChat(id, fresh) {
  const r = await api('/api/diagnose', {id, fresh: !!fresh}); if (r.error) return toast(r.error);
  chats[id] = {job: r.job, events: [], busy: true, next: 0}; attach(id, 0); if (tab === 'claude' && sel === id) pChat(get(id), $('#pb'));
}
function attach(id, from) {
  const c = chats[id]; c.es?.close();
  const es = c.es = new EventSource(`/api/diagnose/stream?job=${c.job}&from=${from}&t=${encodeURIComponent(TOKEN)}`);
  es.onmessage = e => { const ev = JSON.parse(e.data); c.next = Number(e.lastEventId) + 1; c.busy = ev.type !== 'done'; if (ev.type !== 'done') c.events.push(ev); if (ev.type === 'done') es.close(); if (sel === id && tab === 'claude') pChat(get(id), $('#pb')); };
}
function pChat(a, b) {
  if (!a || !b) return; const c = chats[a.id];
  if (!$('#log')) b.innerHTML = `<div class="chat"><div class="log" id="log"></div><form id="cf"><input id="ci" placeholder="Ask a follow-up…" autocomplete="off"><button class="btn pri">Send</button><button type="button" class="btn" id="cstop">Stop</button></form></div>`;
  const log = $('#log'); $('#cstop').onclick = () => api('/api/diagnose', {id: a.id, stop: true});
  $('#cf').onsubmit = async e => { e.preventDefault(); const v = $('#ci').value.trim(), c2 = chats[a.id]; if (!v || !c2 || c2.busy) return; $('#ci').value = ''; const r = await api('/api/diagnose', {id: a.id, job: c2.job, message: v}); if (r.error) return toast(r.error); c2.busy = true; attach(a.id, c2.next); pChat(a, $('#pb')); };
  if (!c) { log.innerHTML = `<div class="sub">No diagnosis yet.</div><p class="sub" style="font-size:12px;margin:6px 0 0">Diagnose sends this agent's details and the log lines Claude reads to Claude, through your Claude Code sign-in.</p><p><button class="btn pri" id="go">${I.sparkles} Diagnose with Claude</button></p>`; $('#go').onclick = () => startChat(a.id); $('#ci').disabled = true; return; }
  const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 60;
  log.innerHTML = c.events.map(m => `<div class="msg ${m.type}">${m.type === 'tool' ? esc(m.name) + ': ' : ''}${esc(m.text)}</div>`).join('') + (c.busy ? '<div class="sub">Claude is working…</div>' : '<p><button class="btn" id="again">Start a fresh diagnosis</button></p>');
  if (atBottom) log.scrollTop = log.scrollHeight;
  $('#again')?.addEventListener('click', () => { c.es?.close(); delete chats[a.id]; startChat(a.id, true); });
  $('#ci').disabled = c.busy;
}
function diagnose(id) { open(id, 'claude'); if (!chats[id]) startChat(id); }

// ---------------------------------------------------------------- actions, menus, dialogs
async function act(id, what) {
  const a = get(id), n = a.name;
  const verb = {run: 'Run', restart: 'Restart', stop_run: 'Stop the current run of', turn_off: 'Turn off', turn_on: 'Turn on'}[what];
  const go = async note => {
    const r = await api('/api/action', {id, action: what});
    if (what === 'turn_off' && r.ok && note) { setNote(id, note); }
    toast(`${n}: ${r.ok ? 'done' : 'failed. ' + r.message}`); setTimeout(load, 1200);
  };
  if (what === 'turn_off') modal(`Turn off ${n}? It stays off until you turn it on.`, go, true);
  else if (what === 'stop_run') modal(`Stop the current run of ${n}?`, go);
  else if (a.sends_email && ['run', 'restart'].includes(what)) modal(`${n} sends email. ${verb} it now?`, go);
  else go();
}
function modal(msg, yes, ask) {
  const m = document.createElement('div'); m.className = 'modal';
  m.innerHTML = `<div><p style="margin:0 0 ${ask ? 8 : 14}px">${esc(msg)}</p>${ask ? '<input class="note" id="mnote" placeholder="Why? Optional note" style="border-color:var(--line);margin-bottom:14px">' : ''}<div class="row" style="justify-content:flex-end"><button class="btn" id="mn">Cancel</button><button class="btn pri" id="my">Confirm</button></div></div>`;
  document.body.appendChild(m); if (ask) $('#mnote').focus(); $('#mn').onclick = () => m.remove(); $('#my').onclick = () => { const v = ask ? $('#mnote').value.trim() : undefined; m.remove(); yes(v); };
}
let menuEl; const closeMenu = () => { menuEl && menuEl.remove(); menuEl = null; };
function menu(id, x, y) {
  closeMenu(); const a = get(id); menuEl = document.createElement('div'); menuEl.className = 'menu'; menuEl.style.left = Math.min(x, innerWidth - 170) + 'px'; menuEl.style.top = y + 'px';
  menuEl.innerHTML = (a.kind === 'launchd' ? `<button data-m="run">Run now</button><button data-m="restart">Restart</button>${a.pid || a.status === 'running' || a.status === 'stuck' ? '<button data-m="stop_run">Stop run</button>' : ''}<hr><button data-m="turn_off" style="color:var(--bad)">Turn off</button><hr>` : '<button disabled>Managed elsewhere</button><hr>') + '<button data-m="logs">View logs</button><button data-m="details">Details</button>';
  document.body.appendChild(menuEl);
  menuEl.querySelectorAll('button[data-m]').forEach(b => b.onclick = e => { e.stopPropagation(); const m = b.dataset.m; closeMenu(); if (m === 'logs') open(id, 'logs'); else if (m === 'details') open(id, 'details'); else act(id, m); });
}
function wire(root) {
  root.querySelectorAll('[data-diag]').forEach(b => b.onclick = e => { e.stopPropagation(); diagnose(b.dataset.diag); });
  root.querySelectorAll('[data-logs]').forEach(b => b.onclick = e => { e.stopPropagation(); open(b.dataset.logs, 'logs'); });
  root.querySelectorAll('[data-more]').forEach(b => b.onclick = e => { e.stopPropagation(); const r = b.getBoundingClientRect(); menu(b.dataset.more, r.left, r.bottom + 4); });
  root.querySelectorAll('[data-act]').forEach(b => b.onclick = e => { e.stopPropagation(); act(b.dataset.id, b.dataset.act); });
  root.querySelectorAll('tr.r,.card').forEach(r => { if (r.dataset.id) r.onclick = () => open(r.dataset.id, 'analytics'); });
}

// ---------------------------------------------------------------- add dialog
let ad = null;
function addDialog(kind) { ad = {step: kind ? 2 : 1, kind: kind || null, q: '', results: null, pick: null, find: null, err: '', helpers: false, hiddenCount: 0, helperCount: 0}; if (ad.step === 2) adSearch(); adRender(true); }
let searchTimer;
async function adSearch() {
  const kind = ad.kind, qq = ad.q; const r = await api(`/api/search?kind=${kind}&q=${encodeURIComponent(qq)}&helpers=${ad.helpers ? 1 : 0}`);
  if (!ad || ad.kind !== kind || ad.q !== qq) return; ad.results = r.results; ad.hiddenCount = r.hidden || 0; ad.helperCount = r.helpers || 0; adRender();
}
function adRender(first) {
  const hadQ = document.activeElement && document.activeElement.id === 'adq', caret = hadQ ? document.activeElement.selectionStart : 0;
  let m = $('#addm'); if (!m) { m = document.createElement('div'); m.id = 'addm'; m.className = 'modal'; document.body.appendChild(m); m.onclick = e => { if (e.target === m) adClose(); }; }
  const k = ad.kind === 'skill' ? 'skill' : 'agent'; let body = '';
  if (ad.step === 1) body = `<h3 style="margin:0 0 4px;font-size:16px">Add to the dashboard</h3><p class="sub" style="margin:0 0 12px">You don't need to know where anything lives.</p>
   <button class="opt" data-k="skill"><div><b>A skill</b><span>Instructions Claude follows. Shows its version and which agents use it.</span></div></button>
   <button class="opt" data-k="agent"><div><b>An agent or background program</b><span>Something that runs on its own but isn't scheduled through ${SCHED()} or the Claude app.</span></div></button>
   <p class="sub" style="font-size:12px;margin:10px 0 0">Scheduled ${WINP() ? 'Task Scheduler tasks' : 'launchd jobs'} and Claude tasks show up on their own.</p>`;
  if (ad.step === 2) {
    const res = ad.results;
    body = `<h3 style="margin:0 0 10px;font-size:16px">Find the ${k}</h3><label class="fld"><span>Name or what it does</span><input id="adq" value="${esc(ad.q)}" placeholder="Try: report, sync, qa" autocomplete="off"></label>
    <div class="sub" style="font-size:12px;margin-bottom:6px">${res == null ? 'Searching…' : res.length ? res.length + (k === 'skill' ? ' found on this computer' : ' found in your skills and projects') : 'Nothing matched.'}</div>
    ${(res || []).map((x, i) => `<div class="res" data-pick="${i}"><div style="flex:1;min-width:0"><b style="font-weight:600">${esc(x.name)}</b> ${x.version ? `<span class="tagc">v${esc(x.version)}</span>` : ''}${x.plugin ? `<span class="tagn">plugin${x.members.length > 1 ? ' · ' + x.members.length + ' skills' : ''}</span>` : (x.source ? `<span class="sub" style="font-size:11px"> from ${esc(x.source)}${x.older ? ' · newest of ' + (x.older + 1) + ' copies' : ''}</span>` : '')}<div class="sub" style="font-size:12px">${esc(x.description)}</div>${x.plugin && x.members.length > 1 ? `<div class="sub" style="font-size:11px">Includes: ${esc(x.members.slice(0, 6).join(', '))}${x.members.length > 6 ? ' and ' + (x.members.length - 6) + ' more' : ''}</div>` : ''}<div class="p">${esc(x.path)}</div></div><div style="display:flex;gap:6px"><button class="btn pri">Select</button>${k === 'skill' && x.key ? `<button class="btn" data-hide="${i}" title="Hide this suggestion">Hide</button>` : ''}</div></div>`).join('')}
    ${k === 'skill' && res ? `<div class="row" style="margin-top:8px;font-size:12px;gap:14px">${ad.helperCount || ad.helpers ? `<label style="display:flex;gap:6px;align-items:center"><input type="checkbox" id="adhelp" ${ad.helpers ? 'checked' : ''}> Show helper skills (${ad.helperCount})</label>` : ''}${ad.hiddenCount ? `<a href="#" id="adrestore" style="color:var(--accent)">Restore ${ad.hiddenCount} hidden</a>` : ''}</div><div class="sub" style="font-size:11px;margin-top:4px">Helper skills are ones that only other skills use. Adding a plugin adds one entry for it, not each skill inside.</div>` : ''}
    ${ad.find ? findBox() : `<div class="row" style="margin-top:10px"><button class="btn" id="adclaude">${I.sparkles} Can't find it? Ask Claude to find it</button><span class="sub" style="font-size:12px">Claude searches your skills and project folders for it.</span></div>${ad.err ? `<div class="err">${esc(ad.err)}</div>` : ''}`}
    <div class="row" style="justify-content:flex-end;margin-top:14px"><button class="btn" id="adback">Back</button><button class="btn" id="adcancel">Cancel</button></div>`;
  }
  if (ad.step === 3) { const p = ad.pick; body = `<h3 style="margin:0 0 10px;font-size:16px">Add ${esc(p.name)}</h3><div style="font:11px ui-monospace,Menlo,Consolas,monospace;color:var(--dim);margin-bottom:10px;word-break:break-all">${esc(p.path)}${p.version ? ' · v' + esc(p.version) : ''}</div>
   <label class="fld"><span>Name</span><input id="adn" value="${esc(p.name)}"></label><label class="fld"><span>Description</span><input id="add" value="${esc(p.description || '')}"></label>
   ${k === 'agent' ? `<label class="fld"><span>How do we know it's working?</span><select id="adh"><option value="proc">Its process is running</option><option value="hb">A file it updates (heartbeat)</option><option value="none">Don't check yet</option></select></label><label class="fld" id="adhw" style="display:none"><span id="adhl"></span><input id="adhv"></label>` : ''}
   <label class="fld"><span>Note (optional)</span><input id="adnote" placeholder="Anything future you should know"></label>
   <div class="err" id="aderr"></div><div class="row" style="justify-content:flex-end"><button class="btn" id="adback">Back</button><button class="btn pri" id="adgo">Add to dashboard</button></div>`; }
  m.innerHTML = `<div class="wide">${body}</div>`;
  m.querySelectorAll('[data-k]').forEach(b => b.onclick = () => { ad.kind = b.dataset.k; ad.step = 2; ad.results = null; adSearch(); adRender(true); });
  m.querySelectorAll('[data-pick]').forEach(r => r.onclick = () => { ad.pick = ad.results[+r.dataset.pick]; ad.step = 3; adRender(); });
  m.querySelectorAll('[data-hide]').forEach(b => b.onclick = async e => { e.stopPropagation(); await api('/api/skills/hide', {key: ad.results[+b.dataset.hide].key}); ad.results = null; adRender(); adSearch(); });
  const hp = $('#adhelp'); if (hp) hp.onchange = () => { ad.helpers = hp.checked; ad.results = null; adRender(); adSearch(); };
  const rs = $('#adrestore'); if (rs) rs.onclick = async e => { e.preventDefault(); await api('/api/skills/restore', {}); ad.results = null; adRender(); adSearch(); };
  m.querySelectorAll('[data-found]').forEach(r => r.onclick = () => { ad.pick = ad.find.found; ad.step = 3; adRender(); });
  const q2 = $('#adq'); if (q2 && hadQ) { q2.focus(); q2.setSelectionRange(caret, caret); }
  if (q2) { q2.oninput = () => { ad.q = q2.value; ad.err = ''; ad.results = null; clearTimeout(searchTimer); searchTimer = setTimeout(adSearch, 250); }; if (first) q2.focus(); }
  const c = $('#adclaude'); if (c) c.onclick = () => { if (!ad.q.trim()) { ad.err = 'Type a name or what it does first, so Claude knows what to look for.'; adRender(); return; } adFind(); };
  const bk = $('#adback'); if (bk) bk.onclick = () => { ad.step = ad.step === 3 ? 2 : 1; if (ad.step === 1) ad.kind = null; adRender(); };
  const x = $('#adcancel'); if (x) x.onclick = adClose;
  const h = $('#adh'); if (h) { const sync = () => { const v = h.value, w = $('#adhw'); w.style.display = v === 'none' ? 'none' : 'block'; $('#adhl').textContent = v === 'proc' ? 'Text in its command line' : 'Heartbeat file'; if (!$('#adhv').value || $('#adhv').dataset.auto) { $('#adhv').value = v === 'proc' ? ad.pick.path.split('/').pop() : ''; $('#adhv').dataset.auto = 1; } }; h.onchange = sync; sync(); $('#adhv').oninput = () => delete $('#adhv').dataset.auto; }
  const g = $('#adgo'); if (g) g.onclick = adSave;
}
function findBox() {
  const f = ad.find; return `<div style="background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px;margin-top:10px">${f.lines.map(l => `<div class="msg tool">${esc(l)}</div>`).join('')}${f.done ? (f.found ? `<div class="res" data-found="1" style="margin-top:6px"><div style="flex:1;min-width:0"><b style="font-weight:600">${esc(f.found.name)}</b> <span class="tagn">found by Claude</span><div class="sub" style="font-size:12px">${esc(f.found.description || '')}</div><div class="p">${esc(f.found.path)}</div></div><button class="btn pri">Select</button></div>` : '<div class="sub">Claude didn\'t find a match. Try different words.</div>') : '<div class="sub">Claude is looking…</div>'}</div>`;
}
async function adFind() {
  const kind = ad.kind, r = await api('/api/find', {kind, q: ad.q}); ad.find = {lines: [], text: '', done: false, found: null}; adRender();
  const es = new EventSource(`/api/diagnose/stream?job=${r.job}&from=0&t=${encodeURIComponent(TOKEN)}`);
  es.onmessage = e => { if (!ad || !ad.find) return es.close(); const ev = JSON.parse(e.data), f = ad.find;
    if (ev.type === 'tool') f.lines.push(ev.name + ': ' + ev.text); if (ev.type === 'text') f.text += ev.text + '\n';
    if (ev.type === 'done') { es.close(); f.done = true; const mt = f.text.match(/FOUND:\s*(\{.*\}|null)/s); try { const j = mt && JSON.parse(mt[1]); if (j && j.path) f.found = {name: j.name || ad.q, path: j.path, description: j.description || '', version_file: j.version_file && j.version_file !== 'null' ? j.version_file : null, version: null}; } catch (_) {} }
    adRender(); };
}
async function adSave() {
  const p = ad.pick, name = $('#adn').value.trim(); if (!name) { $('#aderr').textContent = 'Enter a name.'; return; }
  const body = {kind: ad.kind, name, path: p.path, description: $('#add').value, version_file: p.version_file, note: $('#adnote').value.trim()};
  const h = $('#adh'); if (h && h.value === 'proc') body.process_match = $('#adhv').value.trim(); if (h && h.value === 'hb') body.heartbeat = $('#adhv').value.trim();
  const r = await api('/api/register', body); if (!r.ok) { $('#aderr').textContent = r.message; return; }
  const wasSkill = ad.kind === 'skill'; adClose(); toast(name + ': added'); view = wasSkill ? 'skills' : 'overview'; await load(); render();
}
function adClose() { const m = $('#addm'); if (m) m.remove(); ad = null; }

// ---------------------------------------------------------------- global
document.addEventListener('click', e => { if (menuEl && !e.target.closest('.menu')) closeMenu(); });
$('#scrim').onclick = close;
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') { const m = document.querySelector('.modal'); if (m) { if (m.id === 'addm') adClose(); else m.remove(); } else if (menuEl) closeMenu(); else if (sel) close(); }
  if (e.key === '/' && !['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement.tagName)) { e.preventDefault(); view = 'overview'; render(); $('#q').focus(); }
});
const tip = $('#tip');
document.addEventListener('mousemove', e => { const t = e.target.closest && e.target.closest('[data-tip]'); if (!t) { tip.style.opacity = 0; return; } tip.textContent = t.dataset.tip; tip.style.opacity = 1; tip.style.left = Math.min(e.clientX + 12, innerWidth - 270) + 'px'; tip.style.top = (e.clientY + 14) + 'px'; });
$('#add').onclick = () => addDialog();
$('#theme').onclick = () => { const l = document.documentElement.dataset.theme === 'light'; document.documentElement.dataset.theme = l ? '' : 'light'; $('#theme').textContent = l ? 'Light' : 'Dark'; try { localStorage.setItem('ad-theme', l ? 'dark' : 'light'); } catch (e) {} };
try { if (localStorage.getItem('ad-theme') === 'light') { document.documentElement.dataset.theme = 'light'; $('#theme').textContent = 'Dark'; } } catch (e) {}
setInterval(renderStatus, 1000); setInterval(load, 15000);
// The menu bar icon opens a specific agent through this.
window.openAgent = id => { view = 'overview'; if (get(id)) open(id, 'analytics'); else load().then(() => get(id) && open(id, 'analytics')); };
load().then(() => { if (START_HASH.startsWith('#agent=')) window.openAgent(decodeURIComponent(START_HASH.slice(7))); });
