// Diff legible: líneas añadidas y quitadas con signo explícito, no solo con color.
import { el } from './util.js';

const RE_HUNK = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)$/;

export function analizarDiff(texto) {
  const filas = [];
  let a = 0;
  let b = 0;
  let enHunk = false;
  let anadidas = 0;
  let quitadas = 0;
  for (const linea of String(texto).replace(/\r\n?/g, '\n').split('\n')) {
    const h = RE_HUNK.exec(linea);
    if (h) {
      a = parseInt(h[1], 10);
      b = parseInt(h[2], 10);
      enHunk = true;
      filas.push({ tipo: 'hunk', texto: `Desde la línea ${b}${h[3] ? ' ·' + h[3] : ''}` });
      continue;
    }
    if (!enHunk && /^(diff |index |--- |\+\+\+ |new file|deleted file)/.test(linea)) {
      filas.push({ tipo: 'meta', texto: linea });
      continue;
    }
    if (linea.startsWith('\\')) {
      filas.push({ tipo: 'meta', texto: linea });
      continue;
    }
    if (linea.startsWith('+')) {
      filas.push({ tipo: 'add', a: '', b: b++, texto: linea.slice(1) });
      anadidas++;
    } else if (linea.startsWith('-')) {
      filas.push({ tipo: 'del', a: a++, b: '', texto: linea.slice(1) });
      quitadas++;
    } else {
      const t = linea.startsWith(' ') ? linea.slice(1) : linea;
      filas.push({ tipo: 'ctx', a: a++, b: b++, texto: t });
    }
  }
  while (filas.length && filas[filas.length - 1].tipo === 'ctx' && filas[filas.length - 1].texto === '') filas.pop();
  return { filas, anadidas, quitadas };
}

function tablaFilas(filas, etiqueta) {
  const cuerpo = el('tbody');
  for (const f of filas) {
    if (f.tipo === 'meta') {
      cuerpo.appendChild(el('tr', { class: 'diff-meta' }, el('td', { colspan: '4' }, f.texto)));
      continue;
    }
    if (f.tipo === 'hunk') {
      cuerpo.appendChild(el('tr', { class: 'diff-hunk' }, el('td', { colspan: '4' }, f.texto)));
      continue;
    }
    const signo = f.tipo === 'add' ? '+' : f.tipo === 'del' ? '−' : '';
    const nombre = f.tipo === 'add' ? 'línea añadida' : f.tipo === 'del' ? 'línea quitada' : 'sin cambios';
    cuerpo.appendChild(el('tr', { class: `diff-${f.tipo}` },
      el('td', { class: 'diff-n', 'aria-hidden': 'true' }, String(f.a ?? '')),
      el('td', { class: 'diff-n', 'aria-hidden': 'true' }, String(f.b ?? '')),
      el('td', { class: 'diff-s' }, el('span', { 'aria-hidden': 'true' }, signo), el('span', { class: 'solo-lectores' }, nombre + ': ')),
      el('td', { class: 'diff-t' }, f.texto || ' ')));
  }
  return el('table', { class: 'diff-tabla', 'aria-label': etiqueta }, cuerpo);
}

export function renderDiff(texto, etiqueta = 'Cambios propuestos') {
  const { filas, anadidas, quitadas } = analizarDiff(texto);
  const resumen = el('p', { class: 'diff-resumen' },
    el('span', { class: 'diff-mas' }, `+${anadidas}`), ' ',
    el('span', { class: 'diff-menos' }, `−${quitadas}`),
    ` líneas`);
  return el('div', { class: 'diff' }, resumen,
    el('div', { class: 'diff-scroll', tabindex: '0', role: 'region', 'aria-label': etiqueta }, tablaFilas(filas, etiqueta)));
}

// Archivo nuevo: todo el contenido cuenta como añadido.
export function renderArchivoNuevo(contenido) {
  const lineas = String(contenido).replace(/\r\n?/g, '\n').split('\n');
  if (lineas.length && lineas[lineas.length - 1] === '') lineas.pop();
  const filas = lineas.map((t, k) => ({ tipo: 'add', a: '', b: k + 1, texto: t }));
  const resumen = el('p', { class: 'diff-resumen' }, el('span', { class: 'diff-mas' }, `+${filas.length}`), ' líneas, archivo nuevo');
  return el('div', { class: 'diff' }, resumen,
    el('div', { class: 'diff-scroll', tabindex: '0', role: 'region', 'aria-label': 'Contenido del archivo nuevo' }, tablaFilas(filas, 'Contenido del archivo nuevo')));
}
