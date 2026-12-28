// Trabajo en curso: quién está tocando qué en los worktrees y ramas del proyecto, y dónde se cruzan.
// Sale de git, no de las sesiones: una sesión dice quién estuvo activo, no qué worktree edita.
import { state, authHeaders } from './state.js';

const POLL_MS = 30000;
const esc = value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
const RISK = {high: 'alto', medium: 'medio'};

let timer = null;
let requestId = 0;
let lastSignature = '';

function ago(seconds) {
  if (!seconds) return '';
  const minutes = Math.max(0, Math.round((Date.now() / 1000 - seconds) / 60));
  if (minutes < 60) return `hace ${minutes} min`;
  const hours = Math.round(minutes / 60);
  return hours < 48 ? `hace ${hours} h` : `hace ${Math.round(hours / 24)} d`;
}

function renderItem(item) {
  const pending = item.uncommitted_files.length + item.untracked_files.length;
  const counts = [
    item.commits_ahead ? `${item.commits_ahead} commits` : '',
    item.committed_files.length ? `${item.committed_files.length} confirmados` : '',
    pending ? `${pending} sin confirmar` : '',
  ].filter(Boolean).join(' · ');
  const files = [...item.uncommitted_files, ...item.untracked_files, ...item.committed_files];
  const symbols = item.symbols.length
    ? item.symbols.map(esc).join(', ') + (item.symbol_count > item.symbols.length ? ` y ${item.symbol_count - item.symbols.length} más` : '')
    : 'sin símbolos indexados';
  return `<div class="work-item">
    <div class="activity-request"><b>${esc(item.branch || '(sin rama)')}</b></div>
    <div class="activity-meta" title="${esc(item.worktree || '')}">${esc(item.worktree || 'sin worktree')} · ${esc(ago(item.last_change_at))}</div>
    <div class="activity-meta">${esc(counts)}</div>
    <div class="activity-meta">Símbolos: ${symbols}</div>
    <details class="activity-files"><summary>${files.length} archivos</summary><ul>${files.slice(0, 30).map(file => `<li title="${esc(file)}"><span>${esc(file)}</span></li>`).join('')}</ul></details>
  </div>`;
}

function render(data) {
  const el = document.getElementById('work-in-progress');
  if (!el) return;
  const overlaps = (data.overlaps || []).map(pair => `<li class="work-overlap ${esc(pair.risk)}">
      <b>${esc(RISK[pair.risk] || pair.risk)}</b> ${pair.between.map(esc).join(' ↔ ')}
      <span class="activity-why">${esc((pair.shared_symbols.length ? pair.shared_symbols : pair.shared_files).slice(0, 6).join(', '))}${pair.both_uncommitted.length ? ' · ambos sin confirmar' : ''}</span></li>`).join('');
  const agents = (data.active_agents || []).map(agent =>
    `<li><b>${esc(agent.agent_id)}</b> <span class="activity-meta">${esc(ago(agent.last_activity_at))}</span><span class="activity-why">${esc(agent.task)}</span></li>`).join('');
  const agentList = agents ? `<div class="help-section">Agentes activos (24 h)</div><ul class="activity-entities">${agents}</ul>` : '';
  if (data.git_repository === false) {
    // Sin git no hay ramas que comparar: decir "nada se cruza" sería falso.
    el.innerHTML = `<p class="activity-note">${esc(data.note)}</p>${agentList}`;
    return;
  }
  el.innerHTML = `
    ${overlaps ? `<ul class="activity-entities">${overlaps}</ul>` : '<p class="activity-note">Nada se cruza ahora.</p>'}
    <div class="activity-list">${(data.work || []).map(renderItem).join('') || `<p class="activity-note">Sin cambios abiertos frente a <code>${esc(data.base)}</code>.</p>`}</div>
    ${agentList}
    <p class="activity-note">${esc(data.note)}</p>`;
}

export async function loadWorkInProgress() {
  if (!state.activePath) return;
  const current = ++requestId;
  try {
    const response = await fetch('/api/work-in-progress?path=' + encodeURIComponent(state.activePath), {headers:authHeaders(), cache:'no-store'});
    const data = await response.json();
    if (current !== requestId) return;
    if (!response.ok || data.ok === false) throw new Error(data.error || `HTTP ${response.status}`);
    const signature = JSON.stringify([data.work, data.overlaps, data.active_agents]);
    if (signature !== lastSignature) { lastSignature = signature; render(data); }
  } catch (error) {
    if (current !== requestId) return;
    const el = document.getElementById('work-in-progress');
    if (el) el.innerHTML = `<p class="activity-note">No se pudo cargar el trabajo en curso: ${esc(error.message)}</p>`;
  }
}

export function watchWorkInProgress(open) {
  clearInterval(timer);
  timer = null;
  if (open) { loadWorkInProgress(); timer = setInterval(loadWorkInProgress, POLL_MS); }
}

export function resetWorkForProject(open) {
  lastSignature = '';
  const el = document.getElementById('work-in-progress');
  if (el) el.innerHTML = '';
  if (open) loadWorkInProgress();
}
