// Renderizador de Markdown propio, pequeño y seguro.
//
// Garantías:
//  - El texto nunca se interpreta como HTML: todo se arma con createElement y
//    createTextNode, así que <script>, onerror= y similares quedan como texto.
//  - Solo se emiten estas etiquetas (lista blanca):
//    p, br, strong, em, del, code, pre, a, ul, ol, li, blockquote, h1-h6, hr,
//    table, thead, tbody, tr, th, td, div, span, button (copiar código).
//  - Enlaces solo http, https y mailto, con rel="noopener noreferrer".
//  - Las imágenes no se cargan: se muestran como enlace con su texto alternativo.

import { copiarTexto, el, icono } from './util.js';

export const ETIQUETAS_PERMITIDAS = new Set([
  'p', 'br', 'strong', 'em', 'del', 'code', 'pre', 'a', 'ul', 'ol', 'li', 'blockquote',
  'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'hr', 'table', 'thead', 'tbody', 'tr', 'th', 'td',
  'div', 'span', 'button', 'svg', 'path',
]);

const ESQUEMAS = new Set(['http:', 'https:', 'mailto:']);

// El analizador de URL del navegador ya descarta tabuladores y saltos de línea dentro del
// esquema ("java\tscript:"), así que la decisión se toma sobre el protocolo normalizado.
export function urlSegura(crudo) {
  if (typeof crudo !== 'string') return null;
  const t = crudo.trim();
  if (!t || t.length > 2048) return null;
  let u;
  try {
    u = new URL(t);
  } catch {
    return null;
  }
  return ESQUEMAS.has(u.protocol) ? u.href : null;
}

// ---------- bloques ----------

const RE_FENCE = /^ {0,3}(`{3,}|~{3,})\s*([^`\s]*)[^`]*$/;
const RE_ENCABEZADO = /^ {0,3}(#{1,6})[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$/;
const RE_HR = /^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$/;
const RE_ITEM = /^([ \t]*)([-*+]|\d{1,9}[.)])[ \t]+(.*)$/;
const RE_SEP_TABLA = /^[ \t]*\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$/;

function abreFence(linea) {
  const m = RE_FENCE.exec(linea);
  if (!m) return null;
  return { marca: m[1][0], largo: m[1].length, lengua: m[2] };
}

function cierraFence(linea, f) {
  const m = /^ {0,3}(`{3,}|~{3,})[ \t]*$/.exec(linea);
  return !!m && m[1][0] === f.marca && m[1].length >= f.largo;
}

// Divide el texto en bloques de primer nivel. Un bloque sin cerrar (código a medias
// durante el stream) se mantiene unido hasta el final.
export function parseBloques(texto) {
  const lineas = String(texto).replace(/\r\n?/g, '\n').split('\n');
  const bloques = [];
  let actual = [];
  let fence = null;
  const cerrar = () => {
    if (actual.length) bloques.push(actual.join('\n'));
    actual = [];
  };
  for (const l of lineas) {
    if (fence) {
      actual.push(l);
      if (cierraFence(l, fence)) {
        cerrar();
        fence = null;
      }
      continue;
    }
    const f = abreFence(l);
    if (f) {
      cerrar();
      fence = f;
      actual.push(l);
      continue;
    }
    if (l.trim() === '') {
      cerrar();
      continue;
    }
    actual.push(l);
  }
  cerrar();
  return bloques;
}

function nodosBloque(src, prof = 0) {
  const lineas = src.split('\n');
  const salida = [];
  let i = 0;
  while (i < lineas.length) {
    const l = lineas[i];
    const f = abreFence(l);
    if (f) {
      const cuerpo = [];
      i++;
      while (i < lineas.length && !cierraFence(lineas[i], f)) cuerpo.push(lineas[i++]);
      i++;
      salida.push(bloqueCodigo(cuerpo.join('\n'), f.lengua));
      continue;
    }
    const h = RE_ENCABEZADO.exec(l);
    if (h) {
      salida.push(el('h' + h[1].length, null, inline(h[2])));
      i++;
      continue;
    }
    if (RE_HR.test(l)) {
      salida.push(el('hr'));
      i++;
      continue;
    }
    if (l.includes('|') && i + 1 < lineas.length && RE_SEP_TABLA.test(lineas[i + 1]) && lineas[i + 1].includes('-')) {
      const filas = [l, lineas[i + 1]];
      i += 2;
      while (i < lineas.length && lineas[i].includes('|') && lineas[i].trim() !== '') filas.push(lineas[i++]);
      salida.push(tabla(filas));
      continue;
    }
    if (/^ {0,3}>/.test(l)) {
      const interior = [];
      while (i < lineas.length && /^ {0,3}>/.test(lineas[i])) {
        interior.push(lineas[i].replace(/^ {0,3}> ?/, ''));
        i++;
      }
      const bq = el('blockquote');
      if (prof < 4) {
        for (const b of parseBloques(interior.join('\n'))) for (const n of nodosBloque(b, prof + 1)) bq.appendChild(n);
      } else bq.appendChild(el('p', null, interior.join('\n')));
      salida.push(bq);
      continue;
    }
    if (RE_ITEM.test(l)) {
      const region = [];
      while (i < lineas.length && (RE_ITEM.test(lineas[i]) || (/^[ \t]+\S/.test(lineas[i]) && region.length))) {
        region.push(lineas[i++]);
      }
      salida.push(lista(region));
      continue;
    }
    // párrafo: se corta si empieza otro bloque
    const parrafo = [];
    while (i < lineas.length) {
      const x = lineas[i];
      if (parrafo.length && (abreFence(x) || RE_ENCABEZADO.test(x) || RE_HR.test(x) || /^ {0,3}>/.test(x) || /^([-*+]|1[.)])[ \t]+\S/.test(x))) break;
      parrafo.push(x);
      i++;
    }
    salida.push(el('p', null, inline(parrafo.join('\n'))));
  }
  return salida;
}

function sangria(texto) {
  let n = 0;
  for (const c of texto) n += c === '\t' ? 4 : 1;
  return n;
}

function lista(lineas) {
  const items = [];
  for (const l of lineas) {
    const m = RE_ITEM.exec(l);
    if (m) {
      items.push({ nivel: sangria(m[1]), ordenada: /\d/.test(m[2]), num: parseInt(m[2], 10), texto: m[3] });
    } else if (items.length) {
      items[items.length - 1].texto += '\n' + l.trim();
    }
  }
  const raiz = { nivel: items[0].nivel, ordenada: items[0].ordenada, nodo: null };
  raiz.nodo = crearLista(items[0]);
  const pila = [raiz];
  let ultimoLi = null;
  for (const it of items) {
    while (pila.length > 1 && it.nivel < pila[pila.length - 1].nivel) pila.pop();
    let tope = pila[pila.length - 1];
    if (it.nivel > tope.nivel && ultimoLi) {
      const nueva = { nivel: it.nivel, ordenada: it.ordenada, nodo: crearLista(it) };
      ultimoLi.appendChild(nueva.nodo);
      pila.push(nueva);
      tope = nueva;
    } else if (it.ordenada !== tope.ordenada && pila.length > 1) {
      pila.pop();
      tope = pila[pila.length - 1];
    }
    const li = el('li', null, inline(it.texto));
    tope.nodo.appendChild(li);
    ultimoLi = li;
  }
  return raiz.nodo;
}

function crearLista(item) {
  const n = el(item.ordenada ? 'ol' : 'ul');
  if (item.ordenada && Number.isFinite(item.num) && item.num !== 1 && item.num < 10000) n.setAttribute('start', String(item.num));
  return n;
}

function celdas(fila) {
  let t = fila.trim();
  if (t.startsWith('|')) t = t.slice(1);
  if (t.endsWith('|') && !t.endsWith('\\|')) t = t.slice(0, -1);
  const res = [];
  let actual = '';
  for (let i = 0; i < t.length; i++) {
    if (t[i] === '\\' && t[i + 1] === '|') {
      actual += '|';
      i++;
    } else if (t[i] === '|') {
      res.push(actual.trim());
      actual = '';
    } else actual += t[i];
  }
  res.push(actual.trim());
  return res;
}

function tabla(filas) {
  const cab = celdas(filas[0]);
  const alin = celdas(filas[1]).map((c) => {
    const izq = c.startsWith(':');
    const der = c.endsWith(':');
    return izq && der ? 'centro' : der ? 'derecha' : izq ? 'izquierda' : '';
  });
  const n = cab.length;
  const t = el('table');
  const trCab = el('tr');
  cab.forEach((c, k) => trCab.appendChild(el('th', { scope: 'col', class: alin[k] ? `al-${alin[k]}` : '' }, inline(c))));
  t.appendChild(el('thead', null, trCab));
  const cuerpo = el('tbody');
  for (const f of filas.slice(2)) {
    const cs = celdas(f);
    const tr = el('tr');
    for (let k = 0; k < n; k++) tr.appendChild(el('td', { class: alin[k] ? `al-${alin[k]}` : '' }, inline(cs[k] ?? '')));
    cuerpo.appendChild(tr);
  }
  t.appendChild(cuerpo);
  return el('div', { class: 'tabla-envuelta', tabindex: '0', role: 'region', 'aria-label': 'Tabla' }, t);
}

function bloqueCodigo(codigo, lengua) {
  const limpia = /^[\w+#.-]{1,24}$/.test(lengua || '') ? lengua : '';
  const boton = el('button', { type: 'button', class: 'copiar', 'aria-label': 'Copiar código' }, icono('copiar', 15), el('span', null, 'Copiar'));
  const code = el('code', null, codigo);
  boton.addEventListener('click', async () => {
    const ok = await copiarTexto(code.textContent);
    const txt = boton.querySelector('span');
    txt.textContent = ok ? 'Copiado' : 'No se pudo copiar';
    setTimeout(() => {
      txt.textContent = 'Copiar';
    }, 1600);
  });
  return el('div', { class: 'codigo' },
    el('div', { class: 'codigo-barra' }, el('span', { class: 'codigo-lengua' }, limpia), boton),
    el('pre', { tabindex: '0' }, code));
}

// ---------- en línea ----------

function cierreCorchete(s, desde) {
  let nivel = 0;
  for (let i = desde; i < s.length; i++) {
    const c = s[i];
    if (c === '\\') i++;
    else if (c === '[') nivel++;
    else if (c === ']') {
      nivel--;
      if (nivel === 0) return i;
    }
  }
  return -1;
}

function leerDestino(s, desde) {
  // s[desde] === '('. Devuelve {url, fin} con fin = índice tras ')'.
  let i = desde + 1;
  while (s[i] === ' ') i++;
  let url = '';
  if (s[i] === '<') {
    const f = s.indexOf('>', i);
    if (f < 0) return null;
    url = s.slice(i + 1, f);
    i = f + 1;
  } else {
    let nivel = 0;
    const ini = i;
    while (i < s.length) {
      const c = s[i];
      if (c === '\\') {
        i += 2;
        continue;
      }
      if (c === '(') nivel++;
      else if (c === ')') {
        if (nivel === 0) break;
        nivel--;
      } else if (/\s/.test(c)) break;
      i++;
    }
    url = s.slice(ini, i);
  }
  while (s[i] === ' ') i++;
  if (s[i] === '"' || s[i] === "'") {
    const q = s[i];
    const f = s.indexOf(q, i + 1);
    if (f < 0) return null;
    i = f + 1;
    while (s[i] === ' ') i++;
  }
  if (s[i] !== ')') return null;
  return { url: url.replace(/\\([()])/g, '$1'), fin: i + 1 };
}

function enlace(href, hijos) {
  const seguro = urlSegura(href);
  if (!seguro) return el('span', null, hijos);
  const a = el('a', { href: seguro, rel: 'noopener noreferrer', target: '_blank' });
  for (const h of hijos) a.appendChild(h);
  return a;
}

function buscarCierre(s, desde, delim) {
  let i = desde;
  while (i < s.length) {
    const c = s[i];
    if (c === '\\') {
      i += 2;
      continue;
    }
    if (c === '`') {
      const run = /^`+/.exec(s.slice(i))[0];
      const cierre = s.indexOf(run, i + run.length);
      i = cierre < 0 ? i + run.length : cierre + run.length;
      continue;
    }
    if (i > desde && s.startsWith(delim, i) && !/\s/.test(s[i - 1])) {
      // Un * suelto no cierra cuando forma parte de un **.
      if (delim.length === 1 && (s[i + 1] === delim || s[i - 1] === delim)) {
        i++;
        continue;
      }
      return i;
    }
    i++;
  }
  return -1;
}

export function inline(texto, prof = 0) {
  const s = String(texto);
  const salida = [];
  let buf = '';
  const vaciarBuf = () => {
    if (buf) {
      salida.push(document.createTextNode(buf));
      buf = '';
    }
  };
  let i = 0;
  while (i < s.length) {
    const c = s[i];
    if (c === '\\' && i + 1 < s.length && /[\\`*_{}[\]()#+\-.!|~<>]/.test(s[i + 1])) {
      buf += s[i + 1];
      i += 2;
      continue;
    }
    if (c === '\n') {
      vaciarBuf();
      salida.push(el('br'));
      i++;
      continue;
    }
    if (c === '`') {
      const run = /^`+/.exec(s.slice(i))[0];
      const fin = s.indexOf(run, i + run.length);
      if (fin > 0) {
        let cuerpo = s.slice(i + run.length, fin);
        if (/^ .* $/s.test(cuerpo) && cuerpo.trim()) cuerpo = cuerpo.slice(1, -1);
        vaciarBuf();
        salida.push(el('code', null, cuerpo.replace(/\n/g, ' ')));
        i = fin + run.length;
        continue;
      }
      buf += run;
      i += run.length;
      continue;
    }
    if ((c === '[' || (c === '!' && s[i + 1] === '[')) && prof < 5) {
      const ini = c === '!' ? i + 1 : i;
      const cierre = cierreCorchete(s, ini);
      if (cierre > 0 && s[cierre + 1] === '(') {
        const dest = leerDestino(s, cierre + 1);
        if (dest) {
          const interior = s.slice(ini + 1, cierre);
          vaciarBuf();
          const hijos = interior.trim() ? inline(interior, prof + 1) : [document.createTextNode(dest.url)];
          salida.push(enlace(dest.url, hijos));
          i = dest.fin;
          continue;
        }
      }
    }
    if (c === '<') {
      const m = /^<((?:https?:\/\/|mailto:)[^\s<>]+)>/.exec(s.slice(i));
      if (m) {
        vaciarBuf();
        salida.push(enlace(m[1], [document.createTextNode(m[1])]));
        i += m[0].length;
        continue;
      }
    }
    if (c === 'h' && /^https?:\/\//.test(s.slice(i, i + 8)) && !/[A-Za-z0-9]/.test(s[i - 1] || ' ')) {
      const m = /^https?:\/\/[^\s<>"'`]+/.exec(s.slice(i));
      let url = m[0];
      while (/[.,;:!?)\]}]$/.test(url)) {
        if (url.endsWith(')') && (url.match(/\(/g) || []).length >= (url.match(/\)/g) || []).length) break;
        url = url.slice(0, -1);
      }
      if (url.length > 8) {
        vaciarBuf();
        salida.push(enlace(url, [document.createTextNode(url)]));
        i += url.length;
        continue;
      }
    }
    if ((c === '*' || c === '_' || c === '~') && prof < 5) {
      const doble = s[i + 1] === c;
      const delim = doble ? c + c : c;
      const valido = c !== '~' || doble;
      if (valido && !/\s/.test(s[i + delim.length] || ' ')) {
        const permiteGuionBajo = c !== '_' || !/[A-Za-z0-9]/.test(s[i - 1] || ' ');
        if (permiteGuionBajo) {
          const fin = buscarCierre(s, i + delim.length, delim);
          const despues = s[fin + delim.length];
          if (fin > i + delim.length && (c !== '_' || !/[A-Za-z0-9]/.test(despues || ' '))) {
            vaciarBuf();
            const etiqueta = c === '~' ? 'del' : doble ? 'strong' : 'em';
            const n = el(etiqueta);
            for (const h of inline(s.slice(i + delim.length, fin), prof + 1)) n.appendChild(h);
            salida.push(n);
            i = fin + delim.length;
            continue;
          }
        }
      }
    }
    buf += c;
    i++;
  }
  vaciarBuf();
  return salida;
}

// ---------- API pública ----------

export function renderBloque(src) {
  const cont = el('div', { class: 'bloque' });
  for (const n of nodosBloque(src)) cont.appendChild(n);
  cont._src = src;
  return cont;
}

// Actualiza un contenedor en el sitio: solo se vuelven a dibujar los bloques que cambiaron,
// de modo que durante el stream no hay parpadeo y la selección y el scroll se conservan.
export function pintarMd(contenedor, texto) {
  const bloques = parseBloques(texto);
  const hijos = contenedor.children;
  for (let i = 0; i < bloques.length; i++) {
    const actual = hijos[i];
    if (actual && actual._src === bloques[i]) continue;
    const nuevo = renderBloque(bloques[i]);
    if (actual) contenedor.replaceChild(nuevo, actual);
    else contenedor.appendChild(nuevo);
  }
  while (contenedor.children.length > bloques.length) contenedor.lastElementChild.remove();
  return contenedor;
}

export function renderMarkdown(texto) {
  const c = el('div', { class: 'md' });
  return pintarMd(c, texto);
}

// Resalta con <mark> un fragmento de búsqueda: escapa todo salvo las marcas <mark>.
export function fragmentoConMarcas(fragmento) {
  const frag = document.createDocumentFragment();
  const partes = String(fragmento || '').split(/(<mark>|<\/mark>)/);
  let dentro = false;
  for (const p of partes) {
    if (p === '<mark>') dentro = true;
    else if (p === '</mark>') dentro = false;
    else if (p) frag.appendChild(dentro ? el('mark', null, p) : document.createTextNode(p));
  }
  return frag;
}
