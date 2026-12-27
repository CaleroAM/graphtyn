// Encuadre del grafo. El lienzo nace del tamaño de su contenedor (sin eso, force-graph toma el de la
// ventana y centra la vista fuera del lienzo visible), se encuadra solo mientras la simulación se
// asienta, hasta que la persona mueve la vista, y sigue cada cambio de tamaño del contenedor:
// ventana, barras laterales o el panel de actividad.
import { state } from './state.js';

const PADDING = 40;
const SETTLE_DELAYS = [300, 1200, 3000];

let installed = false;
let touched = false;
let timers = [];

const container = () => document.getElementById('graph-container');

// Ancho y alto del lienzo visible; la ventana sólo si el contenedor aún no tiene tamaño.
export function graphSize() {
  const el = container();
  return [el?.clientWidth || window.innerWidth, el?.clientHeight || window.innerHeight];
}

export function fitGraph(ms = 400) {
  const graph = state.graphInst;
  if (graph && typeof graph.zoomToFit === 'function') graph.zoomToFit(ms, PADDING);
}

// La vista ya la decidió alguien (la persona o un enfoque del panel): no volver a encuadrar todo.
export function stopAutoFraming() {
  touched = true;
  timers.forEach(clearTimeout);
  timers = [];
}

function install() {
  if (installed) return;
  installed = true;
  const el = container();
  // El contenedor sobrevive entre cargas (sólo se vacía), así que basta con escucharlo una vez.
  // En captura: el zoom del grafo detiene la propagación de la rueda y del arrastre.
  el.addEventListener('wheel', stopAutoFraming, { capture: true, passive: true });
  el.addEventListener('pointerdown', stopAutoFraming, { capture: true });
  new ResizeObserver(() => {
    const graph = state.graphInst;
    const [width, height] = graphSize();
    if (!graph || typeof graph.width !== 'function' || !width || !height) return;
    graph.width(width);
    graph.height(height);
    if (!touched) fitGraph(0);
  }).observe(el);
}

// Llamar después de crear cada grafo.
export function frameNewGraph(graph) {
  install();
  touched = false;
  timers.forEach(clearTimeout);
  const loadId = state.graphLoadId;
  const fitIfUntouched = () => { if (!touched && loadId === state.graphLoadId) fitGraph(); };
  timers = SETTLE_DELAYS.map(delay => setTimeout(fitIfUntouched, delay));
  let settled = false;
  if (typeof graph.onEngineStop === 'function') {
    graph.onEngineStop(() => { if (!settled) { settled = true; fitIfUntouched(); } });
  }
}
