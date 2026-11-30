'use strict';
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
let token = sessionStorage.getItem('tc_admin') || '';
let busy = false; // pause polling while the user is dragging a slider / editing
const pendingPatterns = new Map();
let refreshVersion = 0;
let latestState;
let pendingLoad = null;

async function call(path, method = 'GET', body) {
  const r = await fetch('/api/admin' + path, { method, headers: { 'content-type': 'application/json', 'x-admin-token': token }, body: body ? JSON.stringify(body) : undefined });
  if (r.status === 401) { sessionStorage.removeItem('tc_admin'); showGate('Wrong token.'); throw new Error('unauthorized'); }
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || `Request failed (${r.status})`);
  return r.json();
}
function showGate(msg) { $('#gate').classList.remove('hide'); $('#app').classList.add('hide'); $('#gateMsg').textContent = msg || ''; }
function showPatternState(name, on, status = '') {
  const sw = document.querySelector(`[data-toggle="${name}"]`);
  if (!sw) return;
  sw.classList.toggle('on', on);
  sw.disabled = status === 'saving';
  sw.setAttribute('aria-pressed', String(on));
  sw.setAttribute('aria-busy', String(status === 'saving'));
  const label = sw.closest('.pat').querySelector('.pattern-status');
  label.textContent = status === 'saving' ? `${on ? 'On' : 'Off'} · saving…` : status === 'error' ? 'Could not save' : on ? 'On' : 'Off';
  label.className = `pattern-status ${status === 'error' ? 'error' : on ? 'enabled' : ''}`;
}
function showAiStatus(s) {
  const guardrail = pendingPatterns.get('ai_prompt_guardrail');
  const guardrailOn = guardrail ? guardrail.on : !!s.flags.ai_prompt_guardrail?.on;
  $('#aiState').textContent = `AI matcher configured: ${s.ai?.provider === 'bedrock' ? 'Amazon Bedrock' : 'keyword fallback'} · Prompt-attack pattern ${guardrailOn ? 'on (about 1 in 10 synthetic AI matches)' : 'off'}`;
}
function renderLoad(load) {
  if (!busy) {
    $('#rpm').value = load.rpm;
    $('#web').value = load.web_pct;
  }
  $('#rpmV').textContent = $('#rpm').value;
  $('#webV').textContent = $('#web').value;
  $('#lState').textContent = load.running ? `RUNNING · ${load.rpm}/min${load.rpm === 0 ? ' (idle)' : ''}` : 'STOPPED';
  $('#lState').style.color = load.running ? 'var(--ok)' : 'var(--warn)';
  $('#lStart').disabled = !!pendingLoad || load.running;
  $('#lStop').disabled = !!pendingLoad || !load.running;
  $('#rpm').disabled = !!pendingLoad;
  $('#web').disabled = !!pendingLoad;
  for (const button of document.querySelectorAll('[data-rpm]')) {
    button.disabled = !!pendingLoad;
    const selected = load.running && Number(button.dataset.rpm) === load.rpm;
    button.classList.toggle('selected', selected);
    button.setAttribute('aria-pressed', String(selected));
  }
}

function render(s) {
  latestState = s;
  $('#health').innerHTML = Object.entries(s.health).map(([k, v]) => `<span class="badge"><span class="dot ${v ? 'up' : ''}"></span>${esc(k)}</span>`).join(' ');
  renderLoad(pendingLoad || s.load);
  const day = s.randomDay || { running: false, completed: 0, total: 0 };
  $('#randomDay').disabled = day.running;
  $('#randomStop').disabled = !day.running;
  if (day.running) {
    const next = day.next ? `${day.next.action} ${day.next.pattern} at ${new Date(day.next.at).toLocaleTimeString()}` : 'finishing';
    $('#randomState').textContent = `RUNNING ${day.completed}/${day.total} · next: ${next}`;
    $('#randomState').style.color = 'var(--warn)';
  } else {
    $('#randomState').textContent = day.total ? `STOPPED ${day.completed}/${day.total}` : 'NOT SCHEDULED';
    $('#randomState').style.color = 'var(--dim)';
  }

  const editingPattern = document.activeElement && document.activeElement.closest('#patterns');
  if (!editingPattern || $('#patterns').querySelectorAll('.pat').length !== s.patterns.length) {
    let html = '', group = '';
    for (const p of s.patterns) {
      if (p.group !== group) { group = p.group; html += `<div class="grp">${esc(group.toUpperCase())}</div>`; }
      const f = s.flags[p.name] || { on: false, level: 2, store: 'boston' };
      const storeSel = p.store ? `<select data-store="${p.name}">${s.stores.map((st) => `<option ${st === f.store ? 'selected' : ''}>${st}</option>`).join('')}</select>` : '';
      html += `<div class="pat"><button class="sw" data-toggle="${p.name}" aria-label="toggle ${esc(p.label)}" type="button"></button>
        <div><b>${esc(p.label)}</b> <span class="badge">${esc(p.service)}</span> <span class="pattern-status"></span><small>${esc(p.description)}</small></div>
        <select data-level="${p.name}" title="level">${[1, 2, 3, 4, 5].map((n) => `<option ${n === Number(f.level) ? 'selected' : ''} value="${n}">lvl ${n}</option>`).join('')}</select>${storeSel || '<span></span>'}</div>`;
    }
    $('#patterns').innerHTML = html;
  }
  for (const p of s.patterns) {
    const pending = pendingPatterns.get(p.name);
    showPatternState(p.name, pending ? pending.on : !!s.flags[p.name]?.on, pending ? 'saving' : '');
  }
  showAiStatus(s);
  $('#events').innerHTML = s.events.map((e) => {
    const kind = (e.event || '').includes('ENABLED') ? 'ENABLED' : (e.event || '').includes('DISABLED') ? 'DISABLED' : '';
    const bits = [e.pattern, e.level ? 'lvl ' + e.level : '', e.store, e.rpm != null ? e.rpm + '/min' : ''].filter(Boolean).join(' ');
    return `<div><span class="${kind}">${esc(e.event)}</span> ${esc(bits)} <small>${esc(new Date(e.ts).toLocaleTimeString())}</small></div>`;
  }).join('') || '<div>no events yet</div>';
}

async function refresh() {
  const version = ++refreshVersion;
  try { const state = await call('/state'); if (version === refreshVersion) render(state); }
  catch (e) { /* gate shown on 401 */ }
}

async function setPattern(name, on) {
  if (pendingPatterns.has(name)) return;
  const level = Number(document.querySelector(`[data-level="${name}"]`).value);
  const storeEl = document.querySelector(`[data-store="${name}"]`);
  const previous = document.querySelector(`[data-toggle="${name}"]`).classList.contains('on');
  $('#patternError').textContent = '';
  pendingPatterns.set(name, { on });
  showPatternState(name, on, 'saving');
  if (name === 'ai_prompt_guardrail' && latestState) showAiStatus(latestState);
  try {
    await call('/flags/' + name, 'PUT', { on, level, store: storeEl ? storeEl.value : undefined });
    pendingPatterns.delete(name);
    await refresh();
  } catch (e) {
    pendingPatterns.delete(name);
    showPatternState(name, previous, 'error');
    $('#patternError').textContent = `${name}: ${e.message}`;
    if (name === 'ai_prompt_guardrail' && latestState) showAiStatus(latestState);
  }
}
async function setLoad(change) {
  if (pendingLoad || !latestState) return;
  const previous = latestState.load;
  pendingLoad = { ...previous, ...change };
  $('#loadFeedback').textContent = 'Saving load settings…';
  $('#loadFeedback').classList.remove('error');
  renderLoad(pendingLoad);
  try {
    const saved = await call('/load', 'PUT', change);
    pendingLoad = null;
    latestState.load = saved;
    renderLoad(saved);
    $('#loadFeedback').textContent = 'Applied to load generator';
    await refresh();
  } catch (e) {
    pendingLoad = null;
    renderLoad(previous);
    $('#loadFeedback').textContent = `Could not save: ${e.message}`;
    $('#loadFeedback').classList.add('error');
  }
}

document.addEventListener('click', async (e) => {
  const t = e.target.closest('[data-toggle]');
  if (t) setPattern(t.dataset.toggle, !t.classList.contains('on'));
  if (e.target.id === 'lStart') setLoad({ running: true });
  if (e.target.id === 'lStop') setLoad({ running: false });
  if (e.target.dataset && e.target.dataset.rpm) setLoad({ running: true, rpm: Number(e.target.dataset.rpm) });
  if (e.target.id === 'randomDay') { await call('/random-day/start', 'POST'); refresh(); }
  if (e.target.id === 'randomStop') { await call('/random-day/stop', 'POST'); refresh(); }
  if (e.target.id === 'reset') { await call('/reset', 'POST'); refresh(); }
});
document.addEventListener('change', (e) => {
  const lv = e.target.dataset && (e.target.dataset.level || e.target.dataset.store);
  if (lv) {
    const row = e.target.closest('.pat'); const sw = row.querySelector('[data-toggle]');
    if (sw.classList.contains('on')) setPattern(sw.dataset.toggle, true); // re-apply with new level/store
  }
  if (e.target.id === 'rpm' || e.target.id === 'web') {
    busy = false;
    setLoad({ rpm: Number($('#rpm').value), web_pct: Number($('#web').value) });
  }
});
document.addEventListener('input', (e) => {
  if (e.target.id === 'rpm' || e.target.id === 'web') { busy = true; $('#rpmV').textContent = $('#rpm').value; $('#webV').textContent = $('#web').value; }
});

async function enter() {
  token = $('#tok').value || token;
  sessionStorage.setItem('tc_admin', token);
  try { await call('/flags'); $('#gate').classList.add('hide'); $('#app').classList.remove('hide'); refresh(); } catch (e) { /* gate shown */ }
}
$('#go').onclick = enter;
$('#tok').addEventListener('keydown', (e) => { if (e.key === 'Enter') enter(); });
if (token) enter(); else showGate();
setInterval(() => { if (!busy && !$('#app').classList.contains('hide')) refresh(); }, 3000);
