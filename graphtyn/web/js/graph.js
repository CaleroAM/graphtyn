import { state, authHeaders, PALETTES, COMM_COLORS, getCommKey, getMemoryColor, particleProfile, saveVisualPreferences, safePaint } from './state.js';
import { nodeColor, nodeVal, squareNodePainter, isDocOrMedia, paintFocusLabels } from './painters.js';
import { buildPulseSim } from './sim.js';
import { renderKindLegend } from './legend.js';
import { anonymousName } from './help.js';
import { apply2DStyle, apply3DStyle, standard2DLinkColor, paintNodePointerArea } from './styles.js';
import { frameNewGraph, graphSize, stopAutoFraming } from './framing.js';

function endpointId(value) { return value && typeof value === 'object' ? value.id : value; }
function selectedLink(link) {
      const selected = state.selectedNode?.id;
      if (!selected) return true;
      return endpointId(link.source) === selected || endpointId(link.target) === selected;
    }
function memoryLinkColor(link, base) {
      if (state.selectedNode && !selectedLink(link)) return 'rgba(255,255,255,0.06)';
      const relationColors = {
        'invalida': 'rgba(239,68,68,0.88)',
        'verifica': 'rgba(34,197,94,0.82)',
        'depende de': 'rgba(245,158,11,0.74)',
        'sustentada por': 'rgba(6,182,212,0.82)',
        'resulta de': 'rgba(167,139,250,0.82)',
        'genera resultado': 'rgba(6,182,212,0.82)',
        'mide': 'rgba(59,130,246,0.82)',
        'produce': 'rgba(96,165,250,0.78)',
        'declara': 'rgba(148,163,184,0.72)'
      };
      if (relationColors[link.label]) return relationColors[link.label];
      if (link.confidence === 'AMBIGUOUS') return 'rgba(245,158,11,0.62)';
      if (link.confidence === 'INFERRED') return 'rgba(148,163,184,0.22)';
      return base;
    }
function activePalette() { return PALETTES[state.activePalette] || PALETTES.obsidian; }
function activeLinkColor() { return activePalette().link || PALETTES.obsidian.link; }

export function destroyGraph() {
      if (state.graphRequestController) {
        state.graphRequestController.abort();
        state.graphRequestController = null;
      }
      state.graphLoadId += 1;
      disposeGraphInstance();
      document.getElementById('graph-container').innerHTML = '';
    }

// Stops the current graph's simulation, redraw loop and timers. Removing its
// canvas from the DOM does not: a replaced instance kept redrawing off screen.
function disposeGraphInstance() {
      stop3DRotation();
      if (state.neuralTimer) { clearInterval(state.neuralTimer); state.neuralTimer = null; }
      if (state.pulse3dRaf) { cancelAnimationFrame(state.pulse3dRaf); state.pulse3dRaf = null; }
      state.pulseSim = null;
      if (state.holoBgRo) { state.holoBgRo.disconnect(); state.holoBgRo = null; }
      uninstallReliableNodeDrag();
      if (state.graphInst) {
        try { state.graphInst._destructor && state.graphInst._destructor(); } catch(e){}
        state.graphInst = null;
      }
    }

export function showGraphSpinner(msg) {
      document.getElementById('graph-container').innerHTML =
        '<div style="display:flex;flex-direction:column;align-items:center;justify-content:center;height:100%;gap:14px;">' +
        '<div style="width:36px;height:36px;border:3px solid #1e293b;border-top-color:#38bdf8;border-radius:50%;animation:spin 0.8s linear infinite;"></div>' +
        '<div style="color:#475569;font-size:12px;">' + msg + '</div>' +
        '</div>' +
        '<style>@keyframes spin{to{transform:rotate(360deg)}}</style>';
    }

export function buildCommunities(data) {
      // Build community groups by folder
      const groups = Object.create(null);
      data.nodes.forEach(n => {
        const key = getCommKey(n);
        if (!groups[key]) groups[key] = [];
        groups[key].push(n);
      });

      const sorted = Object.entries(groups).sort((a,b) => b[1].length - a[1].length);

      // Build stable color map: community key -> fixed color (not affected by palette)
      state.commColorMap = {};
      state.communityNodes = Object.create(null);
      sorted.forEach(([name], idx) => {
        state.commColorMap[name] = COMM_COLORS[idx % COMM_COLORS.length];
      });

      const el = document.getElementById('community-list');
      el.innerHTML = sorted.map(([name, nodes]) => {
        const count = nodes.length;
        const color = state.commColorMap[name];
        const safeName = escapeHtml(name);
        state.communityNodes[name] = nodes
          .map(node => ({
            id: String(node.id || ''),
            reference: String(node.reference || node.public_id || node.id || ''),
            name: String(node.name || node.id || 'Sin nombre')
          }))
          .sort((a, b) => a.reference.localeCompare(b.reference, undefined, {numeric: true, sensitivity: 'base'}));
        return `
          <div class="community-item">
            <div class="community-row" data-community="${safeName}" onclick="toggleComm(this.dataset.community)">
              <div class="comm-left">
              <label class="chk-wrap" onclick="event.stopPropagation()">
                <input type="checkbox" class="comm-chk" data-comm="${safeName}" checked onchange="applyFilter()">
                <span class="chk-box"><svg viewBox="0 0 24 24"><polyline points="20 6 9 17 4 12"/></svg></span>
              </label>
              <span class="comm-dot" style="background:${color};"></span>
              <span class="comm-name" title="${safeName}">${safeName}</span>
              </div>
              <span class="comm-badge">${count}</span>
            </div>
            <details class="comm-node-details" data-community="${safeName}" ontoggle="renderCommunityNodes(this)">
              <summary><span>IDs de nodos</span></summary>
              <div class="comm-node-ids"><span class="comm-node-loading">Abre para cargar</span></div>
            </details>
          </div>`;
      }).join('');
    }

export function renderCommunityNodes(details) {
      if (!details || !details.open) return;
      const community = details.dataset.community || '';
      const container = details.querySelector('.comm-node-ids');
      if (!container || container.dataset.loaded === '1') return;
      const nodes = state.communityNodes[community] || [];
      container.innerHTML = nodes.length ? nodes.map(node => {
        const safeId = escapeHtml(node.id);
        const safeReference = escapeHtml(node.reference);
        const safeName = escapeHtml(node.name);
        return `<button type="button" class="comm-node-id" data-node-id="${safeId}" title="${safeName}" onclick="event.stopPropagation();focusNode(this.dataset.nodeId)"><code>${safeReference}</code><span>${safeName}</span></button>`;
      }).join('') : '<span class="comm-node-loading">Sin nodos</span>';
      container.dataset.loaded = '1';
    }

export function toggleComm(name) {
      const chk = Array.from(document.querySelectorAll('.comm-chk')).find(input => input.dataset.comm === String(name));
      if (chk) { chk.checked = !chk.checked; applyFilter(); }
    }

export function toggleAllComm(checked) {
      document.querySelectorAll('.comm-chk').forEach(c => c.checked = checked);
      applyFilter();
    }

export function escapeHtml(text) {
      if (text === null || text === undefined) return '';
      const div = document.createElement('div');
      div.textContent = String(text);
      return div.innerHTML;
    }

export async function copyNodeReference(reference) {
      if (!reference) return;
      try {
        await navigator.clipboard.writeText(String(reference));
        const status = document.getElementById('blast-copy-status');
        if (status) status.textContent = 'Referencia copiada';
      } catch (error) {
        window.prompt('Copia esta referencia:', String(reference));
  }
}

async function loadMemoryNodeDetails(node, body) {
      const kind = String(node?.kind || '');
      if (!kind.startsWith('memory_') || !['memory_session', 'memory_episode'].includes(kind)) return;
      const detail = document.getElementById('memory-node-detail');
      if (!detail || !state.activePath) return;
      const requestId = (state.memoryNodeDetailRequestId || 0) + 1;
      state.memoryNodeDetailRequestId = requestId;
      try {
        const response = await fetch('/api/memory/node?path=' + encodeURIComponent(state.activePath) +
          '&reference=' + encodeURIComponent(String(node.reference || node.public_id || '')) + '&limit=20', {headers:authHeaders()});
        const payload = await response.json();
        if (requestId !== state.memoryNodeDetailRequestId || state.selectedNode?.id !== node.id) return;
        if (!response.ok || !payload.ok) throw new Error(payload.error || 'No se pudo cargar el detalle');
        if (payload.node_kind === 'memory_session' && payload.session) {
          const session = payload.session;
          const topics = Array.isArray(payload.topics) ? payload.topics : [];
          detail.innerHTML = '<div style="font-weight:700;color:#38bdf8;margin-bottom:4px;">DETALLE DE SESIÓN</div>' +
            '<div class="node-metadata">' +
            '<strong>Agente</strong><span>' + escapeHtml(session.agent_id || '') + '</span>' +
            '<strong>Tarea</strong><span style="white-space:pre-wrap;">' + escapeHtml(session.task || '') + '</span>' +
            '<strong>Mensajes</strong><span>' + escapeHtml(payload.message_count || 0) + '</span>' +
            '<strong>Temas</strong><span>' + escapeHtml(payload.topic_count || 0) + (payload.topics_returned && payload.topics_returned < payload.topic_count ? ' (mostrando ' + escapeHtml(payload.topics_returned) + ')' : '') + '</span>' +
            '<strong>Estado</strong><span>' + escapeHtml(session.status || '') + '</span>' +
            '</div>' +
            '<div style="font-weight:700;color:#64748b;font-size:10px;margin-top:6px;">TEMAS DE ESTA SESIÓN' + (payload.topics_returned && payload.topics_returned < payload.topic_count ? ' · primeros ' + escapeHtml(payload.topics_returned) : '') + '</div>' +
            '<div style="max-height:180px;overflow-y:auto;display:flex;flex-direction:column;gap:3px;">' +
            (topics.length ? topics.map(topic => '<div style="background:#1a2234;padding:5px 6px;border-radius:4px;cursor:pointer;" data-node-id="topic:' + escapeHtml(topic.id) + '" onclick="focusNode(this.dataset.nodeId)">' +
              '<span style="color:#e2e8f0;display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">' + escapeHtml(topic.title || topic.id) + '</span>' +
              '<span style="color:#64748b;font-size:9px;">' + escapeHtml(topic.reference || '') + ' · ' + escapeHtml(topic.state || '') + ' · ' + escapeHtml(topic.verification || '') + '</span></div>').join('') :
              '<div style="color:#64748b;">Sin temas asociados</div>') + '</div>';
        } else if (payload.node_kind === 'memory_episode' && payload.episode) {
          const episode = payload.episode;
          detail.innerHTML = '<div style="font-weight:700;color:#38bdf8;margin-bottom:4px;">DETALLE DE EPISODIO</div>' +
            '<div class="node-metadata"><strong>Tema</strong><span>' + escapeHtml(episode.topic_reference || '') + '</span>' +
            '<strong>Agente</strong><span>' + escapeHtml(episode.agent_id || '') + '</span>' +
            '<strong>Mensajes fuente</strong><span>' + escapeHtml((episode.message_ids || []).length) + '</span></div>' +
            '<div style="color:#cbd5e1;white-space:pre-wrap;margin-top:5px;"><strong>Problema:</strong> ' + escapeHtml(episode.problem || '') + '</div>' +
            (episode.decisions ? '<div style="color:#cbd5e1;white-space:pre-wrap;margin-top:4px;"><strong>Decisiones:</strong> ' + escapeHtml(episode.decisions) + '</div>' : '') +
            (episode.result ? '<div style="color:#cbd5e1;white-space:pre-wrap;margin-top:4px;"><strong>Resultado:</strong> ' + escapeHtml(episode.result) + '</div>' : '');
        }
      } catch (error) {
        if (requestId === state.memoryNodeDetailRequestId && state.selectedNode?.id === node.id) {
          detail.innerHTML = '<span style="color:#fca5a5;">No se pudo cargar el detalle: ' + escapeHtml(error.message || error) + '</span>';
        }
      }
}

export function applyFilter() {
      const q        = (document.getElementById('search-box')?.value || '').toLowerCase();
      const showFile = document.getElementById('f-file')?.checked ?? true;
      const showMedia = document.getElementById('f-media')?.checked ?? true;
      const showCls  = document.getElementById('f-class')?.checked ?? true;
      const showFn   = document.getElementById('f-func')?.checked ?? true;
      const showAgt  = document.getElementById('f-agent')?.checked ?? true;
      const showRoute = document.getElementById('f-route')?.checked ?? true;
      const relationInputs = Array.from(document.querySelectorAll('.f-relation'));
      const frameworkLabels = new Set(relationInputs.map(input => input.value));
      const activeRelations = new Set(relationInputs.filter(input => input.checked).map(input => input.value));
      const minDeg   = parseInt(document.getElementById('f-deg')?.value || 0);
      const hideIso  = document.getElementById('f-isolated')?.checked ?? false;

      const activeComms = new Set(
        Array.from(document.querySelectorAll('.comm-chk:checked')).map(c => c.dataset.comm)
      );

      const filteredNodes = state.fullData.nodes.filter(n => {
        const k = n.kind || '';
        const isDocMedia = isDocOrMedia(n);

        if (isDocMedia && !showMedia) return false;
        if ((k === 'file' || k === 'module' || k === 'scene' || k === 'asset' || k === 'ui' || k === 'enum') && !isDocMedia && !showFile) return false;
        if ((k === 'class' || k === 'interface' || k === 'csharp' || k === 'struct') && !showCls) return false;
        if ((k === 'function' || k === 'method') && !showFn) return false;
        if ((k.includes('agent') || k.includes('orchestrator') || k.includes('hermes')) && !showAgt) return false;
        if (k === 'route' && !showRoute) return false;
        if (state.webFlowNodeIds && !state.webFlowNodeIds.has(n.id)) return false;
        if ((n.degree || 0) < minDeg)  return false;
        if (hideIso && (n.degree || 0) === 0) return false;

        // Community filter — match by folder name or name prefix
        if (activeComms.size > 0) {
          const key = getCommKey(n);
          if (!activeComms.has(key)) return false;
        }

        const searchable = [n.name, n.details, n.path, n.http_method, n.file, n.container, n.namespace, n.id]
          .filter(Boolean).join(' ').toLowerCase();
        if (q && !searchable.includes(q)) return false;
        return true;
      });

      const ids = new Set(filteredNodes.map(n => n.id));
      const filteredLinks = state.fullData.links.filter(l => {
        const s = typeof l.source === 'object' ? l.source.id : l.source;
        const t = typeof l.target === 'object' ? l.target.id : l.target;
        if (!ids.has(s) || !ids.has(t)) return false;
        return !frameworkLabels.has(l.label) || activeRelations.has(l.label);
      });

      if (state.graphInst) state.graphInst.graphData({ nodes: filteredNodes, links: filteredLinks });
      if (state.pulseSim && state.graphStyle === 'neural') {
        state.pulseSim = buildPulseSim({ nodes: filteredNodes, links: filteredLinks });
      }

      const statsEl = document.getElementById('stats');
      if (statsEl && state.fullData && state.fullData.nodes) {
        if (filteredNodes.length === state.fullData.nodes.length && filteredLinks.length === state.fullData.links.length) {
          statsEl.textContent = `${state.fullData.nodes.length} nodos · ${state.fullData.links.length} conectores`;
        } else {
          statsEl.textContent = `${filteredNodes.length} / ${state.fullData.nodes.length} nodos · ${filteredLinks.length} / ${state.fullData.links.length} conectores`;
        }
      }
    }

export function focusWebFlow(nodeId) {
      const labels = new Set(['invoca ruta', 'despacha', 'valida con', 'crea', 'despacha evento']);
      const links = (state.fullData?.links || []).filter(link => labels.has(link.label));
      const adjacent = new Map();
      links.forEach(link => {
        const source = typeof link.source === 'object' ? link.source.id : link.source;
        const target = typeof link.target === 'object' ? link.target.id : link.target;
        if (!adjacent.has(source)) adjacent.set(source, new Set());
        if (!adjacent.has(target)) adjacent.set(target, new Set());
        adjacent.get(source).add(target);
        adjacent.get(target).add(source);
      });
      const visible = new Set([nodeId]);
      const queue = [nodeId];
      while (queue.length) {
        const current = queue.shift();
        (adjacent.get(current) || []).forEach(next => {
          if (!visible.has(next)) { visible.add(next); queue.push(next); }
        });
      }
      state.webFlowNodeIds = visible;
      const reset = document.getElementById('reset-web-flow');
      if (reset) reset.style.display = 'block';
      applyFilter();
    }

export function clearWebFlow() {
      state.webFlowNodeIds = null;
      state.graphInst?.d3Force?.('x', null);
      state.graphInst?.d3Force?.('y', null);
      const reset = document.getElementById('reset-web-flow');
      if (reset) reset.style.display = 'none';
      applyFilter();
    }

export function onNodeClick(node) {
      if (!node) return closeBlastPanel();
      state.selectedNode = node;

      // Find direct neighbors
      const neighbors = new Set();
      const connectedLinks = [];
      const allLinks = (state.fullData && state.fullData.links) || [];
      const allNodes = (state.fullData && state.fullData.nodes) || [];
      allLinks.forEach(l => {
        const s = typeof l.source === 'object' ? l.source.id : l.source;
        const t = typeof l.target === 'object' ? l.target.id : l.target;
        if (s === node.id) { neighbors.add(t); connectedLinks.push(l); }
        if (t === node.id) { neighbors.add(s); connectedLinks.push(l); }
      });
      state.selectedNeighbors = neighbors;

      const neighborNodes = allNodes.filter(n => neighbors.has(n.id));

      // Link info (label + confidence) per neighbor
      const linkInfo = {};
      connectedLinks.forEach(l => {
        const s = typeof l.source === 'object' ? l.source.id : l.source;
        const t = typeof l.target === 'object' ? l.target.id : l.target;
        const other = s === node.id ? t : s;
        const info = (l.label || 'conecta') + ' · ' + String(l.confidence || 'EXTRACTED').toUpperCase();
        if (!linkInfo[other]) linkInfo[other] = [];
        if (!linkInfo[other].includes(info)) linkInfo[other].push(info);
      });

      const panel = document.getElementById('blast-panel');
      const body = document.getElementById('blast-content');
      if (panel) panel.style.display = 'block';
      if (!body) return;

      const safeName = escapeHtml(node.name || node.id || 'Sin nombre');
      const safeKind = escapeHtml(node.kind || 'nodo');
      const safeId = escapeHtml(node.id || '');
      // Every graph node has a stable technical id. Memory nodes additionally
      // receive a short public reference (N-xxxxxx); old API responses still
      // remain actionable through their technical id.
      const nodeReference = String(node.reference || node.public_id || node.id || '');
      const safeReference = escapeHtml(nodeReference);
      const encodedReference = encodeURIComponent(nodeReference);
      const sourceBlock = node.file
        ? '<div><strong>Origen:</strong> <span style="color:#94a3b8;overflow-wrap:anywhere;">' +
          escapeHtml(node.file) + (node.line ? ':' + node.line : '') + '</span></div>'
        : '';
      const evidenceBlock = node.evidence
        ? '<div style="margin:4px 0;padding:5px 7px;background:#0b1220;border-left:2px solid #10b981;border-radius:4px;overflow-wrap:anywhere;">' +
          '<strong style="color:#10b981;font-size:9px;display:block;margin-bottom:2px;">EVIDENCIA ' +
          escapeHtml((node.parser || 'estructural').toUpperCase()) + '</strong>' +
          '<code style="color:#cbd5e1;font-size:9px;white-space:pre-wrap;">' + escapeHtml(node.evidence) + '</code></div>'
        : '';
      const metadataRows = [
        safeReference ? ['Identificador', nodeReference] : null,
        node.agent_id ? ['Agente', node.agent_id] : null,
        node.session_id ? ['Sesión', node.session_id] : null,
        node.status ? ['Estado memoria', node.status] : null,
        node.verification_level ? ['Nivel de evidencia', node.verification_level] : null,
        node.claim_policy ? ['Política de afirmación', node.claim_policy] : null,
        node.execution_observed != null ? ['Ejecución observada', node.execution_observed ? 'sí' : 'no'] : null,
        node.metric_verification ? ['Verificación de métrica', node.metric_verification] : null,
        node.execution_outcome ? ['Resultado de ejecución', node.execution_outcome] : null,
        node.exit_code != null ? ['Código de salida', node.exit_code] : null,
        node.executor ? ['Ejecutor', node.executor] : null,
        node.stale ? ['Vigencia', 'obsoleta'] : null,
        node.stale_files?.length ? ['Dependencias cambiadas', node.stale_files.join(', ')] : null,
        node.missing_dependencies?.length ? ['Dependencias ausentes', node.missing_dependencies.join(', ')] : null,
        node.execution_errors?.length ? ['Errores de ejecución', node.execution_errors.join(', ')] : null,
        node.ai_status ? ['IA temática', node.ai_status] : null,
        node.ai_model ? ['Modelo IA', node.ai_model] : null,
        node.ai_source_revision != null ? ['Revisión fuente', node.ai_source_revision] : null,
        node.ai_processed_at ? ['IA procesado', new Date(node.ai_processed_at * 1000).toLocaleString()] : null,
        node.ai_error ? ['Error IA', node.ai_error] : null,
        node.observed_commit ? ['Commit observado', node.observed_commit] : null,
        node.http_method ? ['Método', node.http_method] : null,
        node.path ? ['Endpoint', node.path] : null,
        node.container ? ['Contenedor', node.container] : null,
        node.parser ? ['Resolución', node.parser] : null,
      ].filter(Boolean);
      const metadataBlock = metadataRows.length
        ? '<div class="node-metadata">' + metadataRows.map(row => '<strong>' + escapeHtml(row[0]) + '</strong><span>' + escapeHtml(row[1]) + '</span>').join('') + '</div>'
        : '';
      const hasWebFlow = node.kind === 'route' || connectedLinks.some(link =>
        ['invoca ruta', 'despacha', 'valida con', 'crea', 'despacha evento'].includes(link.label));
      const isMemoryNode = String(node.kind || '').startsWith('memory');

      const descText = node.details || (node.id ? node.id.replace(/^(file|symbol):/, '') : 'Sin detalles disponibles');
      const descBlock = (function(){
        state.descExpanded = false;
        const raw = escapeHtml(descText);
        if (raw.length > 130) {
          const shortText = raw.substring(0, 130) + '...';
          return '<div style="margin:5px 0;padding:6px 8px;background:#1e293b;border-radius:6px;border:1px solid #334155;">' +
            '<strong style="color:#38bdf8;font-size:10px;display:block;margin-bottom:2px;">Descripción / Detalle:</strong>' +
            '<span id="desc-short" style="color:#f8fafc;font-size:11px;line-height:1.4;overflow-wrap:anywhere;">' + shortText + '</span>' +
            '<span id="desc-full" style="color:#f8fafc;font-size:11px;line-height:1.4;display:none;overflow-wrap:anywhere;">' + raw + '</span>' +
            '<div><button id="btn-toggle-desc" onclick="toggleNodeDesc()" style="background:none;border:none;color:#38bdf8;cursor:pointer;font-size:10px;padding:2px 0 0 0;font-weight:600;">Ver más ▼</button></div>' +
            '</div>';
        } else {
          return '<div style="margin:5px 0;padding:6px 8px;background:#1e293b;border-radius:6px;border:1px solid #334155;"><strong style="color:#38bdf8;font-size:10px;display:block;margin-bottom:2px;">Descripción / Detalle:</strong><span style="color:#f8fafc;font-size:11px;line-height:1.4;">' + raw + '</span></div>';
        }
      })();

      body.innerHTML =
        '<div><strong>' + (isMemoryNode ? 'Nodo:' : 'Símbolo:') + '</strong> <span style="color:#38bdf8;">' + safeName + '</span></div>' +
        '<div><strong>Tipo:</strong> <span style="color:#f59e0b;">' + safeKind + '</span></div>' +
        (safeReference ? '<div style="display:flex;align-items:center;gap:6px;margin-top:3px;"><strong>Identificador:</strong> <code style="color:#a7f3d0;">' + safeReference + '</code><button class="btn-action" style="padding:2px 6px;" onclick="copyNodeReference(decodeURIComponent(\'' + encodedReference + '\'))">Copiar</button><span id="blast-copy-status" style="color:#64748b;font-size:9px;"></span></div>' : '') +
        sourceBlock +
        metadataBlock +
        evidenceBlock +
        descBlock +
        (isMemoryNode && (node.kind === 'memory_session' || node.kind === 'memory_episode')
          ? '<div id="memory-node-detail" style="margin-top:6px;padding-top:6px;border-top:1px solid #1e293b;color:#cbd5e1;">Cargando detalle…</div>' : '') +
        '<div style="display:flex;gap:12px;margin-top:2px;">' +
          '<span>Grado Total: <strong style="color:#10b981;">' + (node.degree || 0) + '</strong></span>' +
          '<span>Impacto Directo: <strong style="color:#a78bfa;">' + neighborNodes.length + '</strong></span>' +
        '</div>' +
        '<div style="display:flex;gap:5px;flex-wrap:wrap;margin-top:4px;"><button class="btn-action btn-primary" style="justify-content:center;" data-node-id="' + safeId + '" onclick="focusNode(this.dataset.nodeId)">Centrar y Enfocar</button>' +
        (node.kind === 'memory_session' ? '<button class="btn-action" data-session-id="' + escapeHtml(node.session_id || String(node.id || '').replace(/^session:/, '')) + '" onclick="focusMemorySession(this.dataset.sessionId)">Explorar esta sesión</button>' : '') +
        (!isMemoryNode ? '<button class="btn-action" data-node-id="' + safeId + '" onclick="addNodeToContext(this.dataset.nodeId);openQualityPanel()">Añadir al contexto</button>' : '') +
        (hasWebFlow ? '<button class="btn-action" data-node-id="' + safeId + '" onclick="focusWebFlow(this.dataset.nodeId)">Ver flujo web</button>' : '') + '</div>' +
        '<hr style="border:none;border-top:1px solid #1e293b;margin:4px 0;">' +
        '<div style="font-weight:700;color:#64748b;font-size:10px;">VECINOS DIRECTOS (BLAST RADIUS):</div>' +
        '<div style="max-height:110px;overflow-y:auto;display:flex;flex-direction:column;gap:3px;">' +
        (neighborNodes.length ? neighborNodes.slice(0, 15).map(n =>
          '<div style="display:grid;grid-template-columns:minmax(0,1fr);gap:2px;background:#1a2234;padding:5px 6px;border-radius:4px;cursor:pointer;min-width:0;" data-node-id="' + escapeHtml(n.id) + '" onclick="focusNode(this.dataset.nodeId)">' +
            '<span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0;">' + escapeHtml(n.name) + '</span>' +
            '<span style="color:#64748b;font-size:9px;line-height:1.3;min-width:0;overflow-wrap:anywhere;word-break:break-word;">' + escapeHtml(n.kind || '') + (linkInfo[n.id] ? ' · ' + escapeHtml(linkInfo[n.id].join(', ')) : '') + '</span>' +
          '</div>'
        ).join('') : '<div style="color:#64748b;">Sin conexiones directas</div>') +
        '</div>';

      loadMemoryNodeDetails(node, body);

      // Highlight neighbors by dimming others in standard 2D and 3D
      if (state.graphInst) {
        const linkBase = activeLinkColor();
        state.graphInst.nodeColor(n => {
          if (n.id === node.id) return '#ff007f';
          if (neighbors.has(n.id)) return nodeColor(n);
          return 'rgba(255,255,255,0.22)';
        });
        if (typeof state.graphInst.linkColor === 'function') {
          state.graphInst.linkColor(state.activeDim === '2d' && state.graphStyle === 'standard'
            ? standard2DLinkColor
            : l => memoryLinkColor(l, linkBase));
        }
        if (typeof state.graphInst.linkWidth === 'function') {
          state.graphInst.linkWidth(l => selectedLink(l) ? 1.8 : 0.25);
        }
      }
    }

export function nearestNodeAtPointer(event, fallbackNode = null) {
      if (!event || !state.graphInst || state.activeDim !== '2d' ||
          typeof state.graphInst.graph2ScreenCoords !== 'function') return fallbackNode;
      const container = document.getElementById('graph-container');
      if (!container) return fallbackNode;
      const rect = container.getBoundingClientRect();
      const px = event.clientX - rect.left;
      const py = event.clientY - rect.top;
      if (!Number.isFinite(px) || !Number.isFinite(py)) return fallbackNode;

      const nodes = state.graphInst.graphData().nodes || [];
      let nearest = null;
      let nearestDistance = Infinity;
      for (const candidate of nodes) {
        if (!Number.isFinite(candidate.x) || !Number.isFinite(candidate.y)) continue;
        const point = state.graphInst.graph2ScreenCoords(candidate.x, candidate.y);
        if (!point) continue;
        const distance = Math.hypot(point.x - px, point.y - py);
        if (distance < nearestDistance) {
          nearest = candidate;
          nearestDistance = distance;
        }
      }

      // This also recovers clicks that ForceGraph classified as background.
      // A small screen-space limit avoids opening distant nodes on empty space.
      return nearest && nearestDistance <= 16 ? nearest : fallbackNode;
    }

export function handleGraphNodeClick(node, event) {
      onNodeClick(nearestNodeAtPointer(event, node));
    }

export function handleGraphBackgroundClick(event) {
      const nearest = nearestNodeAtPointer(event);
      if (nearest) onNodeClick(nearest);
      else closeBlastPanel();
    }

export function uninstallReliableNodeDrag() {
      const container = document.getElementById('graph-container');
      const handlers = container && container._graphtynDragHandlers;
      if (!handlers) return;
      container.removeEventListener('pointerdown', handlers.down, true);
      container.removeEventListener('pointermove', handlers.move, true);
      container.removeEventListener('pointerup', handlers.up, true);
      container.removeEventListener('pointercancel', handlers.cancel, true);
      container.removeEventListener('click', handlers.click, true);
      delete container._graphtynDragHandlers;
    }

export function installReliableNodeDrag() {
      const container = document.getElementById('graph-container');
      if (!container || state.activeDim !== '2d') return;
      uninstallReliableNodeDrag();

      let drag = null;
      let suppressClickUntil = 0;
      const finish = (event, cancelled) => {
        if (!drag || event.pointerId !== drag.pointerId) return;
        event.preventDefault();
        event.stopImmediatePropagation();
        const node = drag.node;
        const moved = drag.moved;
        node.fx = undefined;
        node.fy = undefined;
        try { container.releasePointerCapture(event.pointerId); } catch (_) {}
        drag = null;
        suppressClickUntil = performance.now() + 350;
        if (!cancelled && !moved) onNodeClick(node);
      };
      const handlers = {
        down(event) {
          if (event.button !== 0 || !state.graphInst || state.activeDim !== '2d') return;
          const node = nearestNodeAtPointer(event);
          if (!node) return; // Preserve normal canvas pan/zoom on empty space.
          event.preventDefault();
          event.stopImmediatePropagation();
          drag = { node, pointerId: event.pointerId, startX: event.clientX, startY: event.clientY, moved: false };
          node.fx = node.x;
          node.fy = node.y;
          try { container.setPointerCapture(event.pointerId); } catch (_) {}
        },
        move(event) {
          if (!drag || event.pointerId !== drag.pointerId || !state.graphInst) return;
          event.preventDefault();
          event.stopImmediatePropagation();
          if (Math.hypot(event.clientX - drag.startX, event.clientY - drag.startY) > 3) drag.moved = true;
          const rect = container.getBoundingClientRect();
          const point = state.graphInst.screen2GraphCoords(event.clientX - rect.left, event.clientY - rect.top);
          if (!point) return;
          drag.node.fx = point.x;
          drag.node.fy = point.y;
          drag.node.x = point.x;
          drag.node.y = point.y;
          if (typeof state.graphInst.d3ReheatSimulation === 'function') state.graphInst.d3ReheatSimulation();
        },
        up(event) { finish(event, false); },
        cancel(event) { finish(event, true); },
        click(event) {
          if (performance.now() < suppressClickUntil) {
            event.preventDefault();
            event.stopImmediatePropagation();
          }
        }
      };
      container._graphtynDragHandlers = handlers;
      container.addEventListener('pointerdown', handlers.down, true);
      container.addEventListener('pointermove', handlers.move, true);
      container.addEventListener('pointerup', handlers.up, true);
      container.addEventListener('pointercancel', handlers.cancel, true);
      container.addEventListener('click', handlers.click, true);
    }

export function closeBlastPanel() {
      state.selectedNode = null;
      state.selectedNeighbors = null;
      const panel = document.getElementById('blast-panel');
      if (panel) panel.style.display = 'none';
      if (state.graphInst) {
        const palette = activePalette();
        const linkBase = palette.link || PALETTES.obsidian.link;
        state.graphInst.nodeColor(n => nodeColor(n));
        if (typeof state.graphInst.linkColor === 'function') state.graphInst.linkColor(
          state.activeDim === '2d' && state.graphStyle === 'standard'
            ? standard2DLinkColor
            : l => memoryLinkColor(l, linkBase)
        );
        if (typeof state.graphInst.linkWidth === 'function') state.graphInst.linkWidth(l => l.confidence === 'AMBIGUOUS' ? (palette.linkW || 1.4) * 1.15 : l.confidence === 'INFERRED' ? (palette.linkW || 1.4) * 0.7 : (palette.linkW || 1.4));
      }
    }

export function focusNode(nodeId) {
      if (!nodeId) return;
      let activeNodes = (state.graphInst && typeof state.graphInst.graphData === 'function')
        ? (state.graphInst.graphData().nodes || [])
        : [];
      let node = activeNodes.find(n => n.id === nodeId);
      if (!node) {
        node = (state.fullData && state.fullData.nodes) ? state.fullData.nodes.find(n => n.id === nodeId) : null;
      }
      if (!node) return;

      if (state.graphInst) {
        stopAutoFraming();
        if (state.activeDim === '2d') {
          if (Number.isFinite(node.x) && Number.isFinite(node.y)) {
            state.graphInst.centerAt(node.x, node.y, 400);
            state.graphInst.zoom(2.5, 400);
          }
        } else {
          if (Number.isFinite(node.x) && Number.isFinite(node.y) && Number.isFinite(node.z)) {
            const dist = 120;
            const h = Math.hypot(node.x, node.y, node.z) || 1;
            const ratio = 1 + dist / h;
            state.graphInst.cameraPosition(
              { x: node.x * ratio, y: node.y * ratio, z: node.z * ratio },
              node,
              1000
            );
          }
        }
      }
      onNodeClick(node);
    }

export function toggleNodeDesc() {
      state.descExpanded = !state.descExpanded;
      const fullEl = document.getElementById('desc-full');
      const shortEl = document.getElementById('desc-short');
      const btn = document.getElementById('btn-toggle-desc');
      if (fullEl && shortEl && btn) {
        fullEl.style.display = state.descExpanded ? 'inline' : 'none';
        shortEl.style.display = state.descExpanded ? 'none' : 'inline';
        btn.textContent = state.descExpanded ? 'Ver menos' : 'Ver más';
      }
    }

export function loadChangesView() {
      if (!state.activePath) {
        document.getElementById('graph-container').innerHTML =
          '<div style="display:flex;align-items:center;justify-content:center;height:100%;color:#475569;font-size:13px;">Selecciona un proyecto</div>';
        return;
      }
      showGraphSpinner('Calculando cambios e impacto...');
      const baseParam = state.prBase ? '&base=' + encodeURIComponent(state.prBase) : '';
      fetch('/api/diff?path=' + encodeURIComponent(state.activePath) + baseParam).then(r => r.json()).then(d => {
        const container = document.getElementById('graph-container');
        const impacted = d.impacted_nodes || [];
        const files = d.changed_files || [];
        const risk = d.risk || {level:'low', score:0, direct:0, transitive:0};
        const conflicts = d.conflicts || [];
        const changedSymbols = d.changed_symbols || [];
        const isClean = files.length === 0;
        const impactCount = Number.isFinite(d.impacted_count) ? d.impacted_count : impacted.length;
        document.getElementById('stats').textContent = files.length + ' cambiados · ' + impactCount + ' impactados';
        container.innerHTML =
          '<div class="changes-view">' +
          '<div style="font-weight:700;color:#f8fafc;font-size:18px;margin-bottom:4px;">Operación · Cambios</div>' +
          '<div style="color:#64748b;font-size:11px;margin-bottom:16px;">Analiza el working tree de Git y recorre consumidores del índice para estimar impacto.</div>' +
          '<div style="display:flex;gap:8px;margin-bottom:12px;"><input id="pr-base-input" value="' + String(state.prBase || '').replace(/"/g, '&quot;') + '" placeholder="Rama base (ej. main)" style="flex:1;background:#111827;border:1px solid #374151;color:#e2e8f0;padding:7px;border-radius:6px;"><button class="btn-action" onclick="setPRBase(document.getElementById(\'pr-base-input\').value)">Analizar PR</button></div>' +
          '<div class="changes-summary"><span class="proj-badge ' + (risk.level === 'high' ? 'pend' : 'ok') + '">' + (isClean ? 'SIN CAMBIOS' : 'RIESGO ' + escapeHtml(String(risk.level).toUpperCase())) + ' · ' + escapeHtml(risk.score) + '/100</span>' +
          '<span style="font-size:11px;color:#94a3b8;">' + escapeHtml(risk.direct) + ' directos · ' + escapeHtml(risk.transitive) + ' transitivos</span></div>' +
          (isClean ? '<div class="changes-empty"><strong>El repositorio está limpio.</strong> No hay cambios locales que usar como origen del radio de impacto. Modifica o agrega un archivo, o escribe una rama en “Analizar PR”.</div>' : '') +
          '<div style="font-weight:700;color:#38bdf8;font-size:14px;margin-bottom:10px;">Cambios sin commitear (git status)</div>' +
          (files.length ? files.slice(0, 40).map(f => '<div style="color:#cbd5e1;font-size:12px;padding:3px 0;border-bottom:1px solid #1e293b;font-family:monospace;">' + escapeHtml(f) + '</div>').join('')
            : '<div style="color:#64748b;font-size:12px;">Sin archivos modificados.</div>') +
          '<div style="font-weight:700;color:#22d3ee;font-size:14px;margin:18px 0 10px;">Símbolos realmente modificados</div>' +
          (changedSymbols.length ? changedSymbols.slice(0, 60).map(s => '<div style="color:#cbd5e1;font-size:12px;padding:4px 0;border-bottom:1px solid #1e293b;"><strong>' + escapeHtml(s.name) + '</strong> · ' + escapeHtml(s.kind) + ' · línea ' + escapeHtml(s.line) + ' <span class="proj-badge ok">' + escapeHtml((s.change_types || []).join(' · ')) + '</span></div>').join('') : '<div style="color:#64748b;font-size:12px;">Los cambios no intersectan símbolos conocidos.</div>') +
          '<div style="font-weight:700;color:#a78bfa;font-size:14px;margin:18px 0 10px;">Radio de impacto (nodos conectados a los cambios)</div>' +
          (impacted.length ? impacted.slice(0, 60).map(i =>
            '<div class="project-item" style="margin-bottom:4px;" data-node-id="' + String(i.node.id || '').replace(/"/g, '&quot;') + '" onclick="openFromChanges(this.dataset.nodeId)">' +
              '<span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">' + escapeHtml(i.node.name) + '</span>' +
              '<span class="proj-badge ' + (i.confidence === 'INFERRED' ? 'pend' : 'ok') + '">' + escapeHtml(i.confidence) + '</span>' +
            '</div>').join('')
            : '<div style="color:#64748b;font-size:12px;">Sin impacto conocido.</div>') +
          '<div style="font-weight:700;color:#f59e0b;font-size:14px;margin:18px 0 10px;">Conflictos Git potenciales</div>' +
          (conflicts.length ? conflicts.map(f => '<div style="font:12px monospace;color:#fca5a5;padding:3px 0;">' + escapeHtml(f) + '</div>').join('') : '<div style="color:#64748b;font-size:12px;">Ninguno detectado. ' + escapeHtml(d.conflict_detection || '') + '</div>') +
          '</div>';
      }).catch(err => {
        document.getElementById('graph-container').innerHTML =
          '<div style="display:flex;align-items:center;justify-content:center;height:100%;color:#ef4444;font-size:13px;">Error al calcular cambios: ' + (err.message || err) + '</div>';
      });
    }

export function setPRBase(base) {
      state.prBase = String(base || '').trim();
      loadChangesView();
    }

export function loadGraph() {
      const loadId = ++state.graphLoadId;
      if (state.graphRequestController) state.graphRequestController.abort();
      state.graphRequestController = new AbortController();
      const requestSignal = state.graphRequestController.signal;
      if (state.activeView === 'changes') { loadChangesView(); return; }
      if (!state.activePath && state.activeView !== 'agents' && !(state.activeView === 'memory' && state.activeAgentId)) {
        document.getElementById('stats').textContent = 'Selecciona un proyecto';
        document.getElementById('graph-container').innerHTML =
          '<div style="display:flex;flex-direction:column;gap:12px;align-items:center;justify-content:center;height:100%;color:#475569;font-size:13px;">Selecciona un proyecto de la lista izquierda' +
          '<button class="btn-action" onclick="startDemo(this)">Probar con un proyecto de ejemplo</button></div>';
        return;
      }
      const url = state.activeView === 'agents'
        ? '/api/graph?view=agents'
        : state.activeView === 'memory'
        ? (state.activeAgentId
          ? '/api/memory/agent-graph?agent_id=' + encodeURIComponent(state.activeAgentId) + '&detail=' + (state.memoryGraphMode === 'detailed' ? 'true' : 'false') + '&limit=400'
          : '/api/memory/graph?path=' + encodeURIComponent(state.activePath) + '&requester_agent=dashboard&view=' + encodeURIComponent(state.memoryGraphView || 'topics') + '&detail=' + (state.memoryGraphMode === 'detailed' ? 'true' : 'false') + '&limit=400&session_limit=100' + (state.memoryFocusSession ? '&session_id=' + encodeURIComponent(state.memoryFocusSession) : ''))
        : state.activeView === 'semantic'
        ? '/api/graph?view=semantic&path=' + encodeURIComponent(state.activePath)
        : '/api/graph?path=' + encodeURIComponent(state.activePath);

      const loadingMessage = state.activeView === 'agents' ? 'Cargando topología de agentes...'
        : state.activeView === 'memory' ? (state.memoryGraphView === 'evidence'
          ? 'Cargando evidencia, ejecuciones y dependencias...'
          : state.memoryFocusSession ? 'Cargando sesión y sus temas...' : 'Cargando sesiones, temas y episodios...')
        : 'Escaneando proyecto...';
      disposeGraphInstance();
      showGraphSpinner(loadingMessage);
      document.getElementById('stats').textContent = 'Cargando...';

      fetch(url, {headers:authHeaders(), signal:requestSignal}).then(async r => {
        const data = await r.json();
        if (!r.ok || data.ok === false) throw new Error(data.error || `HTTP ${r.status}`);
        return data;
      }).then(data => {
        if (loadId !== state.graphLoadId) return;
        // La topología siempre incluye su nodo raíz; sin nada más, está vacía.
        const emptyTopology = state.activeView === 'agents' && (data.nodes || []).length <= 1;
        if (!data.nodes || data.nodes.length === 0 || emptyTopology) {
          const selectedBrain = state.activeView === 'memory' && !state.activeAgentId
            ? state.brainSpaces?.[state.activePath]
            : null;
          const familyMembers = (selectedBrain?.agentIds || []).map(escapeHtml).join(', ');
          const emptyMessage = state.activeView === 'memory'
            ? (state.activeAgentId
              ? 'Sin memorias asociadas a este agente en sus espacios registrados.'
              : selectedBrain?.family
                ? `<div class="memory-family-empty"><strong>${escapeHtml(selectedBrain.name)} todavía no tiene recuerdos compartidos.</strong><br>Este espacio sólo muestra recuerdos que sus miembros publican explícitamente. No copia los chats ni la memoria privada de cada agente.<br><span>Miembros: ${familyMembers || 'sin miembros registrados'}.</span><br><span>Cuando un agente publique un recuerdo con <code>memory_agent_publish</code>, aparecerá aquí.</span></div>`
                : 'Sin memorias capturadas para este proyecto. No hay temas temáticos todavía; abre “Administrar memoria” para importar conversaciones o registra una sesión desde un agente.')
            : emptyTopology
              ? 'Aún no hay agentes observados. Aparecen cuando un agente guarda memoria en un proyecto registrado o cuando configuras una fuente de historial en Acciones → Administrar memoria.'
            : 'Sin nodos de código. Haz clic en Reindexar para escanear el proyecto.';
          document.getElementById('graph-container').innerHTML =
            '<div style="display:flex;align-items:center;justify-content:center;height:100%;color:#475569;font-size:13px;padding:24px;text-align:center;">' + emptyMessage + '</div>';
          document.getElementById('stats').textContent = '0 nodos';
          const badge = document.getElementById('model-badge');
          if (badge && state.activeView === 'memory') badge.textContent = selectedBrain?.family
            ? `${selectedBrain.name} · 0 recuerdos compartidos`
            : 'Memoria compartida · 0 agentes';
          else if (badge) badge.textContent = '';
          document.getElementById('memory-legend-overlay')?.remove();
          buildCommunities(emptyTopology ? {nodes:[], links:[]} : data); updateEstTime();
          return;
        }
        state.fullData = data;
        state.memoryGraphMeta = state.activeView === 'memory' ? (data.metadata || null) : null;
        state.pulseSim = buildPulseSim(data);
        const p = PALETTES[state.activePalette];
        document.getElementById('stats').textContent =
          `${data.nodes.length} nodos · ${data.links.length} conectores`;
        const meta = data.metadata || {};
        const badge = document.getElementById('model-badge');
        if (badge) {
          badge.textContent = state.activeView === 'memory'
            ? (state.activeAgentId
              ? `Memoria del agente · ${(data.metadata || {}).space_count || 0} espacios · ${data.nodes.length} nodos`
              : state.memoryGraphView === 'evidence'
                ? `Evidencia y procedencia · ${data.nodes.length} nodos · ${data.links.length} relaciones`
                : `Memoria ${((data.metadata || {}).mode === 'detailed') ? 'detallada' : 'simplificada'} · ${(((data.metadata || {}).topic_returned ?? (data.metadata || {}).topic_count) || 0)}/${(((data.metadata || {}).topic_total ?? (data.metadata || {}).topic_count) || 0)} temas · ${(((data.metadata || {}).session_returned ?? 0) || 0)}/${(((data.metadata || {}).session_total ?? 0) || 0)} sesiones`)
            : (meta.ai_model ? meta.ai_model : '') + (meta.reindex_mode ? ' · ' + meta.reindex_mode : '');
        }

        if (state.graphStyle !== 'standard' && badge) {
          badge.textContent = (state.graphStyle === 'neural' ? 'Neuronal' : 'Holograma') + ' · ' + (meta.ai_model || state.activeView);
        }

        buildCommunities(data); updateEstTime();

        requestAnimationFrame(() => { updateMemoryLegend(data); updateMemoryFocusBanner(data); });

        const container = document.getElementById('graph-container');
        const [width, height] = graphSize();

        const tooltip = n => {
          if (state.anonymous) {
            return `<div style="background:#111827;border:1px solid #374151;border-radius:6px;padding:7px 11px;font-size:12px;color:#f8fafc;pointer-events:none;">` +
              `<strong>${escapeHtml(anonymousName(n))}</strong> <span style="color:#94a3b8;font-size:10px;">· ${n.degree || 0} conexiones</span></div>`;
          }
          const hasDesc = n.details && n.details.length > 0;
          const safeName = escapeHtml(n.name || '');
          const safeKind = escapeHtml(n.kind || '');
          const safeDetails = hasDesc ? escapeHtml(n.details) : '';
          const safeReference = escapeHtml(n.reference || n.public_id || n.id || '');
          const detailsHtml = hasDesc ? `<br/><span style="color:#38bdf8;font-size:11px;line-height:1.3;display:block;margin-top:3px;">${safeDetails}</span>` : '';
          return `<div style="background:#111827;border:1px solid #374151;border-radius:6px;padding:7px 11px;font-size:12px;color:#f8fafc;max-width:320px;max-height:180px;overflow-y:auto;box-shadow:0 8px 24px rgba(0,0,0,0.5);pointer-events:none;user-select:none;">` +
            `<strong>${safeName}</strong> <span style="color:#64748b;font-size:10px;">(${safeKind}${safeReference ? ' · ' + safeReference : ''})</span>` +
            detailsHtml +
            `<div style="margin-top:5px;font-size:10px;"><span style="color:${nodeColor(n)};font-weight:600;">●</span> <span style="color:#94a3b8;">Conexiones: ${n.degree || 0}</span></div>` +
            `</div>`;
        };

        try {
          if (state.activeDim === '2d') {
            state.graphInst = ForceGraph()(container)
            .width(width).height(height)
            .backgroundColor('#0b0e17')
            .nodeId('id')
            .nodeVal(nodeVal)
            .nodeRelSize(5)
            .nodeCanvasObjectMode(() => 'after')
            .linkCanvasObjectMode(() => 'replace')
            .nodePointerAreaPaint(paintNodePointerArea)
            .autoPauseRedraw(false)
            .enableNodeDrag(true)
            .onNodeDragEnd(node => {
              node.fx = undefined;
              node.fy = undefined;
            })
            .linkHoverPrecision(0)
            .linkPointerAreaPaint(() => {})
            .nodeColor(n => nodeColor(n))
            .nodeLabel(tooltip)
            .onNodeClick(handleGraphNodeClick)
            .onBackgroundClick(handleGraphBackgroundClick)
            .linkColor(l => memoryLinkColor(l, p.link))
            .linkWidth(l => { const width = l.confidence === 'AMBIGUOUS' ? p.linkW * 1.15 : l.confidence === 'INFERRED' ? p.linkW * 0.7 : p.linkW; return state.selectedNode && !selectedLink(l) ? width * 0.2 : width; })
            .linkDirectionalParticles(l => (state.showParticles ? particleProfile(l, 0.006).count : 0))
            .linkDirectionalParticleWidth(2.5)
            .linkDirectionalParticleSpeed(l => particleProfile(l, 0.006).speed)
            .linkDirectionalParticleOffset(l => particleProfile(l, 0.006).offset)
            .linkDirectionalParticleColor(() => p.particle)
            .linkDirectionalArrowLength(() => (state.showArrows ? 5 : 0))
            .linkDirectionalArrowRelPos(0.95)
            .linkCurvature(() => (state.linkStyle === 'curved' ? 0.2 : 0.0))
            .linkLineDash(l => ((state.linkStyle === 'dashed' || l.confidence === 'INFERRED' || l.confidence === 'AMBIGUOUS') ? [4, 4] : null))
            .d3AlphaDecay(0.012)
            .d3VelocityDecay(0.22)
            .d3Force('charge', d3.forceManyBody().strength(-300))
            .d3Force('link',   d3.forceLink().distance(80).strength(0.4))
            .d3Force('collide', d3.forceCollide().radius(22))
            .onRenderFramePost(paintFocusLabels)
            .graphData(data);

            apply2DStyle();
            installReliableNodeDrag();
        } else {
          // Assign initial 3D positions so nodes spread in X, Y, Z sphere
          data.nodes.forEach(n => {
            if (n.x === undefined) n.x = (Math.random() - 0.5) * 600;
            if (n.y === undefined) n.y = (Math.random() - 0.5) * 600;
            if (n.z === undefined) n.z = (Math.random() - 0.5) * 600;
          });
          state.graphInst = ForceGraph3D()(container)
            .width(width).height(height)
            .backgroundColor('#0b0e17')
            .nodeId('id')
            .nodeVal(nodeVal)
            .nodeRelSize(8)
            .nodeColor(n => {
              if (state.selectedNode) {
                if (n.id === state.selectedNode.id) return '#ff007f';
                if (state.selectedNeighbors && state.selectedNeighbors.has(n.id)) return nodeColor(n);
                return 'rgba(255,255,255,0.22)';
              }
              return nodeColor(n);
            })
            .linkHoverPrecision(0)
            .nodeLabel(tooltip).onNodeClick(handleGraphNodeClick).onBackgroundClick(handleGraphBackgroundClick)
            .linkColor(l => memoryLinkColor(l, p.link))
            .linkWidth(l => { const width = l.confidence === 'AMBIGUOUS' ? p.linkW * 1.15 : l.confidence === 'INFERRED' ? p.linkW * 0.7 : p.linkW; return state.selectedNode && !selectedLink(l) ? width * 0.2 : width; })
            .linkDirectionalParticles(l => (state.showParticles ? Math.max(state.linkStyle === 'dashed' ? 3 : 1, particleProfile(l, 0.006).count) : 0))
            .linkDirectionalParticleWidth(() => (state.linkStyle === 'dashed' ? 1.8 : 2.5))
            .linkDirectionalParticleSpeed(l => particleProfile(l, 0.006).speed)
            .linkDirectionalParticleOffset(l => particleProfile(l, 0.006).offset)
            .linkDirectionalArrowLength(() => (state.showArrows ? 5 : 0))
            .linkDirectionalArrowRelPos(0.95)
            .linkCurvature(() => (state.linkStyle === 'curved' ? 0.25 : (state.linkStyle === 'dashed' ? 0.15 : 0.0)))
            .graphData(data);

          // Use 3D internal force engine (prevents 2D planar flattening)
          state.graphInst.d3Force('charge').strength(-250);
          state.graphInst.d3Force('link').distance(75);

          apply3DStyle();
        }

        frameNewGraph(state.graphInst);
        applyFilter();
        } catch(err) {
          console.error("Graph render error:", err);
          document.getElementById('graph-container').innerHTML =
            '<div style="display:flex;flex-direction:column;align-items:center;justify-content:center;height:100%;color:#ef4444;font-size:13px;padding:20px;text-align:center;">' +
            '<strong>Error al renderizar el grafo</strong><br/><span style="color:#94a3b8;font-size:11px;margin-top:6px;">' + err.message + '</span></div>';
        }
      }).catch(err => {
        if (loadId !== state.graphLoadId || err?.name === 'AbortError') return;
        console.error("Fetch error:", err);
        const msg = String(err && err.message || '');
        const isAuth = /401|token/i.test(msg);
        document.getElementById('graph-container').innerHTML =
          '<div style="display:flex;flex-direction:column;align-items:center;justify-content:center;height:100%;color:#ef4444;font-size:13px;padding:20px;text-align:center;">' +
          '<strong>' + (isAuth ? 'Token de acceso requerido' : 'Error al conectar con la API') + '</strong><br/>' +
          '<span style="color:#94a3b8;font-size:11px;margin-top:6px;">' +
          (isAuth
            ? 'Este dashboard se abrió desde la red. Abre Acciones → Administrar memoria, escribe el token en "Token HTTP" y vuelve a seleccionar esta vista.'
            : escapeHtml(msg)) +
          '</span></div>';
      });
    }

function updateMemoryLegend(data) {
      const old = document.getElementById('memory-legend-overlay');
      if (old) old.remove();
      if (state.activeView !== 'memory') return;
      const key = a => '<span class="memory-agent-key"><i data-memory-legend-kind="memory_agent" style="background:' + escapeHtml(getMemoryColor('memory_agent', 'node')) + '"></i>' + escapeHtml(a.id) + '</span>';
      let html = '<div class="memory-legend-title">Tipos de memoria</div>' +
        '<span class="memory-agent-key"><i data-memory-legend-kind="memory_topic" style="background:' + escapeHtml(getMemoryColor('memory_topic', 'node')) + '"></i>tema</span>' +
        '<span class="memory-agent-key"><i data-memory-legend-kind="memory_session" data-memory-legend-halo="memory_session" style="background:' + escapeHtml(getMemoryColor('memory_session', 'node')) + '"></i>sesión</span>' +
        '<span class="memory-agent-key"><i data-memory-legend-kind="memory_episode" style="background:' + escapeHtml(getMemoryColor('memory_episode', 'node')) + '"></i>episodio</span>' +
        '<span class="memory-agent-key"><i data-memory-legend-kind="memory_entity" style="background:' + escapeHtml(getMemoryColor('memory_entity', 'node')) + '"></i>entidad</span>' +
        (state.memoryGraphView === 'evidence'
          ? '<span class="memory-agent-key"><i style="background:' + escapeHtml(getMemoryColor('memory', 'node')) + '"></i>evidencia</span>' +
            '<span class="memory-agent-key"><i style="background:' + escapeHtml(getMemoryColor('memory_execution', 'node')) + '"></i>ejecución</span>' +
            '<span class="memory-agent-key"><i style="background:' + escapeHtml(getMemoryColor('memory_result_artifact', 'node')) + '"></i>resultado JUnit</span>' +
            '<span class="memory-agent-key"><i style="background:' + escapeHtml(getMemoryColor('memory_metric', 'node')) + '"></i>métrica</span>' +
            '<span class="memory-agent-key"><i style="background:' + escapeHtml(getMemoryColor('memory_test', 'node')) + '"></i>prueba</span>' +
            '<div class="memory-legend-title">Relaciones de evidencia</div>' +
            '<span class="memory-agent-key">● sustentada por</span><span class="memory-agent-key">● resulta de</span>' +
            '<span class="memory-agent-key">● genera resultado</span><span class="memory-agent-key">● mide</span>' +
            '<span class="memory-agent-key">● produce (verificada)</span><span class="memory-agent-key">● declara (sin verificar)</span><span class="memory-agent-key">● verifica</span>' +
            '<span class="memory-agent-key">● depende de</span><span class="memory-agent-key" style="color:#f87171">● invalida</span>'
          : '') +
        '<div class="memory-legend-title">Agentes del proyecto</div>' +
        (data.agents || []).map(key).join('');
      if ((data.consulters || []).length) {
        html += '<div class="memory-legend-title">Sólo consultaron</div>' + data.consulters.map(key).join('');
      }
      const overlay = document.createElement('div');
      overlay.id = 'memory-legend-overlay';
      overlay.innerHTML = html;
      document.getElementById('graph-container').appendChild(overlay);
    }

export function updateMemoryFocusBanner(data) {
      const old = document.getElementById('memory-focus-banner');
      if (old) old.remove();
      if (state.activeView !== 'memory') return;
      const meta = data.metadata || {};
      const focused = Boolean(state.memoryFocusSession);
      const hasMore = meta.next_topic_offset !== null && meta.next_topic_offset !== undefined;
      if (!focused && !hasMore) return;
      const banner = document.createElement('div');
      banner.id = 'memory-focus-banner';
      banner.className = 'memory-focus-banner';
      banner.innerHTML = '<span id="memory-focus-topic-count">' + (focused ? 'Sesión enfocada · ' + escapeHtml(state.memoryFocusSession) : 'Proyecto') + ' · ' +
        escapeHtml(String(meta.topic_returned ?? meta.topic_count ?? 0)) + '/' +
        escapeHtml(String(meta.topic_total ?? meta.topic_count ?? 0)) + ' temas</span>' +
        (hasMore ? '<button class="btn-link" onclick="loadMoreMemoryTopics()">Cargar más temas</button>' : '') +
        (focused ? '<button class="btn-link" onclick="clearMemorySessionFocus()">Volver al proyecto</button>' : '');
      document.getElementById('graph-container').appendChild(banner);
    }

export function refreshStyleInPlace() {
      if (!state.graphInst) return;
      if (state.activeDim === '2d') {
        apply2DStyle();
        return;
      }
      if (state.graphStyle === 'standard') {
        if (state.activeView === 'memory' || state.nodeShape === 'squares') {
          apply3DStyle();
        } else {
          state.graphInst.nodeColor(n => nodeColor(n));
        }
        return;
      }
      apply3DStyle();
    }

export function changeGraphStyle() {
      state.graphStyle = document.getElementById('style-sel') ? document.getElementById('style-sel').value : 'standard';
      destroyGraph();
      loadGraph();
    }

export function changeNodeShape() {
      state.nodeShape = document.getElementById('shape-sel') ? document.getElementById('shape-sel').value : 'circles';
      destroyGraph();
      loadGraph();
    }

export function changeNodeColor() {
      const nc = document.getElementById('node-color');
      state.nodeColorHex = nc ? nc.value : null;
      if (state.activeView !== 'memory') {
        state.activePalette = 'custom';
        const palette = document.getElementById('palette-sel');
        if (palette) palette.value = 'custom';
      }
      refreshStyleInPlace();
      renderKindLegend();
    }

export function changeStyleColors() {
      const pc = document.getElementById('pulse-color');
      const lc = document.getElementById('link-color');
      if (pc) state.pulseColorHex = pc.value;
      if (lc) state.linkColorHex = lc.value;
      if (state.activeView !== 'memory') {
        state.activePalette = 'custom';
        const palette = document.getElementById('palette-sel');
        if (palette) palette.value = 'custom';
      }
      refreshStyleInPlace();
    }

export function toggleVertexBlink(on) {
      state.vertexBlinkOn = on;
      saveVisualPreferences();
      refreshStyleInPlace();
    }

export function toggleOrganic3d(on) {
      state.organic3dOn = on;
      refreshStyleInPlace();
    }


export function toggleRotate() {
      state.isRotating = !state.isRotating;
      const btn = document.getElementById('btn-rotate');
      if (btn) btn.classList.toggle('active', state.isRotating);
      if (state.isRotating) start3DRotation();
      else stop3DRotation();
    }


export function start3DRotation() {
      if (state.rotateRaf) cancelAnimationFrame(state.rotateRaf);
      const tick = () => {
        if (!state.isRotating || state.activeDim !== '3d' || !state.graphInst || !state.graphInst.cameraPosition) return;
        const p = state.graphInst.cameraPosition();
        const r = Math.max(Math.hypot(p.x || 0, p.z || 0) || 500, 150);
        state.rotateAngle += 0.0035;
        state.graphInst.cameraPosition({ x: r * Math.sin(state.rotateAngle), y: p.y || 100, z: r * Math.cos(state.rotateAngle) }, undefined, 0);
        state.rotateRaf = requestAnimationFrame(tick);
      };
      state.rotateRaf = requestAnimationFrame(tick);
    }


export function stop3DRotation() {
      if (state.rotateRaf) { cancelAnimationFrame(state.rotateRaf); state.rotateRaf = null; }
    }


export function updateEstTime() {
      const valEl = document.getElementById('est-time-val');
      if (!valEl) return;
      const engine = document.getElementById('engine-sel') ? document.getElementById('engine-sel').value : 'ast_local_llm';
      if (engine === 'ast_pure') {
        valEl.textContent = '< 1 segundo';
        return;
      }
      const nodeCount = (state.fullData && state.fullData.nodes) ? state.fullData.nodes.length : 20;
      if (engine === 'ast_cloud') {
        const sec = Math.ceil(nodeCount * 0.15);
        valEl.textContent = sec >= 60 ? `~${Math.ceil(sec/60)} min` : `~${sec} seg`;
        return;
      }
      if (engine === 'ast_local_llm') {
        const codeNodes = (state.fullData && state.fullData.nodes) ? state.fullData.nodes.filter(n => n.kind !== 'module' && n.kind !== 'dir').length : nodeCount;
        const totalSec = Math.ceil(codeNodes * 0.7);
        if (totalSec < 60) {
          valEl.textContent = `~${totalSec} seg`;
        } else {
          const mins = Math.ceil(totalSec / 60);
          valEl.textContent = `~${mins} min`;
        }
      }
    }
