// Utilidades de interfaz. Todo el DOM se construye con createElement y textContent:
// ningún dato (de modelos, archivos o servidor) pasa por innerHTML.

const SVG_NS = 'http://www.w3.org/2000/svg';

export function el(etiqueta, props, ...hijos) {
  const nodo = document.createElement(etiqueta);
  aplicar(nodo, props);
  anexar(nodo, hijos);
  return nodo;
}

function aplicar(nodo, props) {
  if (!props) return;
  for (const [clave, valor] of Object.entries(props)) {
    if (valor === undefined || valor === null || valor === false) continue;
    if (clave === 'class') nodo.className = valor;
    else if (clave === 'texto') nodo.textContent = valor;
    else if (clave === 'on') {
      for (const [evento, fn] of Object.entries(valor)) nodo.addEventListener(evento, fn);
    } else if (clave === 'datos') Object.assign(nodo.dataset, valor);
    else if (clave === 'aria') {
      for (const [a, b] of Object.entries(valor)) nodo.setAttribute('aria-' + a, String(b));
    } else if (clave.startsWith('on')) continue; // sin manejadores como atributo
    else if (clave === 'style') continue; // la CSP no admite estilos en línea
    else if (valor === true) nodo.setAttribute(clave, '');
    else nodo.setAttribute(clave, String(valor));
  }
}

export function anexar(nodo, hijos) {
  for (const h of hijos) {
    if (h === null || h === undefined || h === false) continue;
    if (Array.isArray(h)) anexar(nodo, h);
    else if (h instanceof Node) nodo.appendChild(h);
    else nodo.appendChild(document.createTextNode(String(h)));
  }
  return nodo;
}

export function vaciar(nodo) {
  while (nodo.firstChild) nodo.removeChild(nodo.firstChild);
  return nodo;
}

export function reemplazar(nodo, ...hijos) {
  vaciar(nodo);
  anexar(nodo, hijos);
  return nodo;
}

const ICONOS = {
  menu: 'M4 6h16M4 12h16M4 18h16',
  plus: 'M12 5v14M5 12h14',
  search: 'M11 4a7 7 0 1 0 0 14a7 7 0 0 0 0-14zM20 20l-4-4',
  ajustes: 'M4 7h9M19 7h1M4 17h1M11 17h9M16 7m-3 0a3 3 0 1 0 6 0a3 3 0 1 0-6 0M8 17m-3 0a3 3 0 1 0 6 0a3 3 0 1 0-6 0',
  derecha: 'M9 6l6 6-6 6',
  abajo: 'M6 9l6 6 6-6',
  carpeta: 'M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z',
  archivo: 'M7 3h7l5 5v13H7zM14 3v5h5',
  enviar: 'M12 19V5M5 12l7-7 7 7',
  detener: 'M7 7h10v10H7z',
  copiar: 'M9 9h10v11H9zM5 15V4h10',
  ok: 'M5 12l5 5 9-10',
  cerrar: 'M6 6l12 12M18 6L6 18',
  subir: 'M12 19V5M6 11l6-6 6 6',
  bajar: 'M12 5v14M6 13l6 6 6-6',
  papelera: 'M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13',
  editar: 'M4 20h4L19 9l-4-4L4 16z',
  clip: 'M20 11l-8.5 8.5a5 5 0 0 1-7-7L13 4a3.5 3.5 0 0 1 5 5l-8.5 8.5a2 2 0 0 1-3-3L14 7',
  recargar: 'M20 11a8 8 0 1 0-2 6M20 5v6h-6',
  alerta: 'M12 4l9 16H3zM12 10v4M12 17v.01',
  escudo: 'M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z',
  asa: 'M9 6h.01M15 6h.01M9 12h.01M15 12h.01M9 18h.01M15 18h.01',
  terminal: 'M4 5h16v14H4zM7 10l3 2-3 2M12 15h5',
  columnas: 'M4 5h7v14H4zM13 5h7v14h-7z',
  chat: 'M4 5h16v11H9l-5 4z',
  salto: 'M5 7h9a4 4 0 0 1 0 8H8M8 12l-3 3 3 3',
  candado: 'M6 11h12v9H6zM8 11V8a4 4 0 0 1 8 0v3',
  info: 'M12 3a9 9 0 1 0 0 18a9 9 0 0 0 0-18zM12 11v6M12 7.5v.01',
  enchufe: 'M9 3v5M15 3v5M6 8h12v3a6 6 0 0 1-12 0zM12 17v4',
};

export function icono(nombre, tam = 18) {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('width', String(tam));
  svg.setAttribute('height', String(tam));
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '1.75');
  svg.setAttribute('stroke-linecap', 'round');
  svg.setAttribute('stroke-linejoin', 'round');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('focusable', 'false');
  svg.setAttribute('class', 'icono');
  const p = document.createElementNS(SVG_NS, 'path');
  p.setAttribute('d', ICONOS[nombre] || ICONOS.info);
  svg.appendChild(p);
  return svg;
}

export function boton(texto, { clase = 'btn', icon, etiqueta, onclick, tipo = 'button', ...resto } = {}) {
  const b = el('button', { type: tipo, class: clase, 'aria-label': etiqueta, ...resto });
  if (icon) b.appendChild(icono(icon));
  if (texto) b.appendChild(el('span', { texto }));
  if (onclick) b.addEventListener('click', onclick);
  return b;
}

export function debounce(fn, ms) {
  let t = null;
  const f = (...a) => {
    clearTimeout(t);
    t = setTimeout(() => fn(...a), ms);
  };
  f.cancelar = () => clearTimeout(t);
  return f;
}

export function esperar(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

const rtf = new Intl.RelativeTimeFormat('es-CL', { numeric: 'auto' });
const fechaCorta = new Intl.DateTimeFormat('es-CL', { day: 'numeric', month: 'short' });
const horaCorta = new Intl.DateTimeFormat('es-CL', { hour: '2-digit', minute: '2-digit' });

export function fechaRelativa(ts) {
  if (!ts) return '';
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return '';
  const seg = (d.getTime() - Date.now()) / 1000;
  const abs = Math.abs(seg);
  if (abs < 45) return 'ahora';
  if (abs < 3600) return rtf.format(Math.round(seg / 60), 'minute');
  if (abs < 86400) return rtf.format(Math.round(seg / 3600), 'hour');
  if (abs < 86400 * 7) return rtf.format(Math.round(seg / 86400), 'day');
  return fechaCorta.format(d).replace('.', '');
}

export function hora(ts) {
  const d = new Date(ts);
  return Number.isNaN(d.getTime()) ? '' : horaCorta.format(d);
}

export function bytes(n) {
  if (n === null || n === undefined) return '';
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(n < 10240 ? 1 : 0)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

export function numero(n) {
  return new Intl.NumberFormat('es-CL').format(n);
}

export function segundos(s) {
  if (s === null || s === undefined) return '';
  return `${s.toFixed(s < 10 ? 1 : 0).replace('.', ',')} s`;
}

export function mmss(s) {
  const t = Math.max(0, Math.round(s));
  return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, '0')}`;
}

// Texto para lectores de pantalla; se lee con educación (aria-live="polite").
let tAnuncio = null;
export function anunciar(texto) {
  const zona = document.getElementById('anuncios');
  if (!zona) return;
  clearTimeout(tAnuncio);
  zona.textContent = '';
  tAnuncio = setTimeout(() => {
    zona.textContent = texto;
  }, 60);
}

export function toast(texto, tipo = 'info', ms = 4500) {
  const zona = document.getElementById('avisos');
  if (!zona) return;
  const t = el('div', { class: `aviso aviso-${tipo}`, role: tipo === 'error' ? 'alert' : 'status' }, texto);
  zona.appendChild(t);
  setTimeout(() => t.remove(), ms);
}

export async function copiarTexto(texto) {
  try {
    await navigator.clipboard.writeText(texto);
    return true;
  } catch {
    const t = el('textarea', { 'aria-hidden': 'true', tabindex: '-1', class: 'solo-lectores' });
    t.value = texto;
    document.body.appendChild(t);
    t.select();
    let ok = false;
    try {
      ok = document.execCommand('copy');
    } catch {
      ok = false;
    }
    t.remove();
    return ok;
  }
}

export function guardarLocal(clave, valor) {
  try {
    localStorage.setItem('planb.' + clave, JSON.stringify(valor));
  } catch {
    /* almacenamiento bloqueado: la interfaz sigue funcionando */
  }
}

export function leerLocal(clave, defecto = null) {
  try {
    const v = localStorage.getItem('planb.' + clave);
    return v === null ? defecto : JSON.parse(v);
  } catch {
    return defecto;
  }
}

// Interruptor accesible (role="switch").
export function interruptor({ id, etiqueta, activo, onchange, descripcion }) {
  const boton = el('button', {
    type: 'button',
    role: 'switch',
    id,
    class: 'interruptor',
    'aria-checked': activo ? 'true' : 'false',
    'aria-label': etiqueta,
  }, el('span', { class: 'interruptor-pomo' }));
  boton.addEventListener('click', () => {
    const nuevo = boton.getAttribute('aria-checked') !== 'true';
    boton.setAttribute('aria-checked', nuevo ? 'true' : 'false');
    onchange?.(nuevo);
  });
  if (descripcion) boton.setAttribute('aria-describedby', descripcion);
  return boton;
}

export function poner(boton, activo) {
  boton.setAttribute('aria-checked', activo ? 'true' : 'false');
}

// Error en tres partes. Acepta {que, por_que, como} o un Error cualquiera.
export function bloqueError(err, { reintentar, extra } = {}) {
  const e = err || {};
  const caja = el('div', { class: 'error-3', role: 'alert' });
  caja.appendChild(el('p', { class: 'error-que' }, e.que || 'Algo falló'));
  if (e.por_que) caja.appendChild(el('p', { class: 'error-por' }, e.por_que));
  if (e.como) caja.appendChild(el('p', { class: 'error-como' }, e.como));
  if (reintentar || extra) {
    const acc = el('div', { class: 'fila' });
    if (reintentar) acc.appendChild(boton('Reintentar', { clase: 'btn btn-suave', icon: 'recargar', onclick: reintentar }));
    if (extra) acc.appendChild(extra);
    caja.appendChild(acc);
  }
  return caja;
}

export function estadoVacio({ titulo, porque, como, accion }) {
  const n = el('div', { class: 'vacio' }, el('h2', { class: 'vacio-titulo' }, titulo));
  if (porque) n.appendChild(el('p', { class: 'vacio-texto' }, porque));
  if (como) n.appendChild(el('p', { class: 'vacio-texto' }, como));
  if (accion) n.appendChild(el('div', { class: 'fila' }, accion));
  return n;
}
