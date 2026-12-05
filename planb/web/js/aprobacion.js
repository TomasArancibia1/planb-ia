// Tarjeta modal de aprobación. Reglas que no se negocian:
//  - Denegar tiene el foco al abrir y es lo que ocurre con Esc o si vence el plazo.
//  - Permitir una vez se activa tras 1 s, así un doble clic accidental no aprueba nada.
//  - Muestra el diff exacto o el comando exacto, la carpeta, el riesgo y la razón del modelo.
import { post } from './api.js';
import { RIESGO as RIESGO_CONECTOR } from './conectores.js';
import { renderArchivoNuevo, renderDiff } from './diff.js';
import { S, emitir } from './estado.js';
import { anunciar, boton, el, icono, mmss, reemplazar, toast } from './util.js';

const cola = []; // solicitudes pendientes, la primera está en pantalla
const vistas = new Set(); // ids ya mostradas o resueltas
let actual = null;
let temporizador = null;
let armado = null;

const TITULOS = {
  escribir_archivo: 'Crear o reemplazar un archivo',
  editar_archivo: 'Editar un archivo',
  ejecutar_comando: 'Ejecutar un comando',
};

const RIESGO = {
  bajo: { texto: 'Riesgo bajo', clase: 'pill pill-ok' },
  medio: { texto: 'Riesgo medio', clase: 'pill pill-aviso' },
  alto: { texto: 'Riesgo alto', clase: 'pill pill-error' },
};

// ---------- acciones de conectores: el detalle completo, en lenguaje legible ----------

const AVISO_RIESGO = {
  lectura: 'Plan B leerá esto del servicio. Lo que vuelva se trata como dato, no como órdenes.',
  escritura: 'Esto cambia datos en el servicio. Plan B no lo puede deshacer.',
  envio: 'Esto se envía a otras personas y no se puede retirar.',
};

function tituloConector(d) {
  if (d.riesgo_conector === 'envio') return `Enviar desde ${d.conector}`;
  if (d.riesgo_conector === 'escritura') return `Cambiar datos en ${d.conector}`;
  return `Leer en ${d.conector}`;
}

function etiquetaClave(k) {
  const t = String(k).replace(/_/g, ' ');
  return t.charAt(0).toUpperCase() + t.slice(1);
}

const esEscalar = (v) => v === null || v === undefined || ['string', 'number', 'boolean'].includes(typeof v);

// Caracteres que no se ven (dirección de lectura, ancho cero, "etiquetas"): se muestran como marcas para que
// no disfracen ni reordenen el texto que la persona aprueba.
const RE_OCULTOS = /[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\u00ad\u061c\u180e]|[\u{e0000}-\u{e007f}]/gu;
const visibles = (s) => String(s).replace(RE_OCULTOS, (c) => `‹U+${c.codePointAt(0).toString(16).toUpperCase()}›`);
// Una racha larga de líneas en blanco empuja lo importante fuera del cuadro con scroll.
const compacta = (t) => t.replace(/(?:[ \t]*\n){5,}/g, (m) => `\n[… ${m.split('\n').length - 1} saltos de línea seguidos …]\n`);

function claseCelda(k) {
  if (/^(antes|actual|anterior|viejo|valor_actual)$/i.test(k)) return 'celda-antes';
  if (/^(despues|después|nuevo|valor_nuevo)$/i.test(k)) return 'celda-despues';
  return '';
}

function tablaDe(items) {
  const columnas = [];
  for (const it of items) for (const k of Object.keys(it)) if (!columnas.includes(k) && columnas.length < 8) columnas.push(k);
  return el('div', { class: 'scroll-x' }, el('table', { class: 'tabla-datos aprob-tabla' },
    el('thead', null, el('tr', null, ...columnas.map((k) => el('th', { scope: 'col' }, etiquetaClave(k))))),
    el('tbody', null, ...items.map((it) => el('tr', null,
      ...columnas.map((k) => el('td', { class: claseCelda(k) }, it[k] === undefined || it[k] === null || it[k] === '' ? '(vacía)' : esEscalar(it[k]) ? visibles(it[k]) : visibles(JSON.stringify(it[k])))))))));
}

function valorLegible(v, nivel = 0) {
  if (v === null || v === undefined || v === '') return el('span', { class: 'ayuda' }, '(vacío)');
  if (typeof v === 'boolean') return el('span', null, v ? 'Sí' : 'No');
  if (typeof v === 'number') return el('span', null, String(v));
  if (typeof v === 'string') {
    const t = compacta(visibles(v));
    return t.includes('\n') || t.length > 90 ? el('pre', { class: 'aprob-texto' }, t) : el('span', { class: 'aprob-valor' }, t);
  }
  if (Array.isArray(v)) {
    if (!v.length) return el('span', { class: 'ayuda' }, '(ninguno)');
    if (v.every(esEscalar)) return el('ul', { class: 'aprob-lista' }, ...v.map((x) => el('li', null, valorLegible(x, nivel + 1))));
    if (v.every((x) => x && typeof x === 'object' && !Array.isArray(x) && Object.values(x).every((y) => esEscalar(y)))) return tablaDe(v);
    return el('ol', { class: 'aprob-lista' }, ...v.map((x) => el('li', null, valorLegible(x, nivel + 1))));
  }
  if (typeof v === 'object') {
    if (nivel > 3) return el('pre', { class: 'aprob-texto' }, JSON.stringify(v, null, 2));
    return el('dl', { class: 'aprob-dl' }, ...Object.entries(v).flatMap(([k, x]) => [
      el('dt', null, etiquetaClave(k)), el('dd', null, valorLegible(x, nivel + 1))]));
  }
  return el('span', null, String(v));
}

function detalleConector(s) {
  const d = s.detalle || {};
  const r = RIESGO_CONECTOR[d.riesgo_conector] || RIESGO_CONECTOR.lectura;
  const nodos = [
    el('p', { class: 'aprob-conector' }, 'Conector: ', el('strong', null, d.conector), ' · ', el('span', { class: r.clase }, r.texto)),
    el('p', { class: 'ayuda' }, AVISO_RIESGO[d.riesgo_conector] || AVISO_RIESGO.lectura),
  ];
  if ((d.advertencias || []).length) {
    nodos.push(el('div', { class: 'aprob-aviso' }, icono('alerta', 18),
      el('div', null, el('strong', null, 'Revisa esto antes de permitir'), el('ul', null, ...d.advertencias.map((m) => el('li', null, m))))));
  }
  nodos.push(el('div', { class: 'aprob-datos' }, valorLegible(d.datos ?? {})));
  if (d.argumentos) {
    nodos.push(el('details', { class: 'aprob-exacto' },
      el('summary', null, 'Ver los datos exactos que recibirá el conector'),
      el('pre', { class: 'aprob-texto' }, visibles(JSON.stringify(d.argumentos, null, 2)))));
  }
  return nodos;
}

export function pendientesEnPantalla() {
  return cola.length + (actual ? 1 : 0);
}

// solicitud: {id, herramienta, resumen, detalle, riesgo, razon_del_modelo, chat_id?, vence_en_s?, modelo?}
export function encolar(solicitud) {
  if (!solicitud || !solicitud.id || vistas.has(solicitud.id)) return;
  vistas.add(solicitud.id);
  cola.push({ ...solicitud, llegada: Date.now() });
  if (!actual) siguiente();
}

export function sincronizarPendientes(lista, chatId) {
  for (const s of lista || []) {
    if (!chatId || s.chat_id === chatId) encolar(s);
  }
}

function siguiente() {
  actual = cola.shift() || null;
  const dlg = document.getElementById('dlg-aprob');
  if (!actual) {
    if (dlg.open) dlg.close();
    return;
  }
  pintar(dlg, actual);
  if (!dlg.open) dlg.showModal();
  const nega = dlg.querySelector('[data-denegar]');
  nega?.focus();
  anunciar(`Plan B necesita tu permiso: ${actual.resumen || TITULOS[actual.herramienta] || actual.herramienta}. Denegar tiene el foco.`);
}

function detalleDe(s) {
  const d = s.detalle || {};
  if (d.conector_id) return detalleConector(s);
  const nodos = [];
  const ruta = d.ruta || d.archivo || d.path;
  if (s.herramienta === 'ejecutar_comando' || d.comando) {
    const cwd = d.cwd || d.carpeta || d.directorio || '';
    nodos.push(el('div', { class: 'terminal' },
      el('div', { class: 'terminal-cab' }, cwd ? `Carpeta: ${cwd}` : 'Carpeta: raíz del proyecto'),
      el('pre', null, String(d.comando ?? s.resumen ?? ''))));
    const motivos = d.motivos || d.advertencias || [];
    if (motivos.length) {
      nodos.push(el('div', { class: 'aprob-aviso' }, icono('alerta', 18),
        el('div', null, el('strong', null, 'Este comando necesita atención extra'), el('ul', null, ...motivos.map((m) => el('li', null, m))))));
    }
    if (d.timeout_s) nodos.push(el('p', { class: 'ayuda' }, `Se corta solo a los ${d.timeout_s} s. No recibe tus claves y no puede leer lo que escribas después.`));
    return nodos;
  }
  if (ruta) nodos.push(el('p', null, 'Archivo: ', el('span', { class: 'aprob-ruta' }, ruta)));
  const diff = d.diff ?? d.cambios;
  const nuevo = d.contenido ?? d.contenido_nuevo;
  if (typeof diff === 'string' && diff.trim()) nodos.push(renderDiff(diff));
  else if (typeof nuevo === 'string') nodos.push(renderArchivoNuevo(nuevo));
  else nodos.push(el('p', { class: 'ayuda' }, 'El servidor no envió el detalle de este cambio. Deniega y pide al modelo que lo vuelva a intentar.'));
  if (d.reemplaza) nodos.push(el('p', { class: 'ayuda' }, 'Este archivo ya existe. Plan B guarda una copia en .planb/respaldo antes de reemplazarlo.'));
  else if (d.respaldo !== false && s.herramienta !== 'ejecutar_comando') nodos.push(el('p', { class: 'ayuda' }, 'Plan B guarda una copia en .planb/respaldo antes de tocar un archivo que ya existe.'));
  return nodos;
}

function pintar(dlg, s) {
  clearInterval(temporizador);
  clearTimeout(armado);
  const riesgo = RIESGO[s.riesgo] || RIESGO.medio;
  dlg.dataset.riesgo = s.riesgo || 'medio';
  const restantes = cola.length;
  const venceEn = (typeof s.vence_en_s === 'number' ? s.vence_en_s : 300) * 1000;
  const venceTs = s.llegada + venceEn;

  const nombreModelo = s.modelo ? `${s.modelo.nombre}${s.modelo.modelo ? ' · ' + s.modelo.modelo : ''}` : 'El modelo';
  const permitir = boton('Permitir una vez', { clase: 'btn btn-primario btn-permitir armando', disabled: true, 'aria-describedby': 'aprob-ayuda-permitir' });
  const denegar = boton('Denegar', { clase: 'btn btn-peligro', datos: { denegar: '1' } });
  denegar.dataset.denegar = '1';
  const venc = el('p', { class: 'aprob-venc', id: 'aprob-venc' });
  let resuelto = false;

  // Al vencer no se envía nada: el servidor deniega solo cuando se cumple su plazo.
  const decidir = async (permitirIt, motivo, { enviar = true } = {}) => {
    if (resuelto) return;
    resuelto = true;
    clearInterval(temporizador);
    clearTimeout(armado);
    permitir.disabled = true;
    denegar.disabled = true;
    if (enviar) {
      try {
        await post(`/api/aprobaciones/${encodeURIComponent(s.id)}`, { decision: permitirIt ? 'permitir' : 'denegar' });
      } catch (e) {
        toast(`${e.que || 'No se pudo enviar la decisión'}. ${e.como || ''}`.trim(), 'error', 7000);
      }
    }
    emitir('aprobacion-resuelta', { id: s.id, permitir: permitirIt });
    if (motivo) toast(motivo, 'info');
    siguiente();
  };

  permitir.addEventListener('click', () => {
    if (!permitir.disabled) decidir(true);
  });
  denegar.addEventListener('click', () => decidir(false));
  dlg.oncancel = (e) => {
    e.preventDefault();
    decidir(false, 'Denegaste la petición.');
  };

  reemplazar(dlg,
    el('div', { class: 'aprob-barra', 'aria-hidden': 'true' }),
    el('div', { class: 'aprob-cab' },
      icono('escudo', 22),
      el('h2', { id: 'aprob-titulo' }, TITULOS[s.herramienta] || (s.detalle?.conector_id ? tituloConector(s.detalle) : `Usar la herramienta ${s.herramienta}`)),
      el('span', { class: riesgo.clase }, riesgo.texto),
      restantes ? el('span', { class: 'pill' }, `${restantes} más en espera`) : null),
    el('div', { class: 'aprob-cuerpo', id: 'aprob-cuerpo' },
      s.resumen ? el('p', null, visibles(s.resumen)) : null,
      el('p', { class: 'aprob-modelo' }, `${nombreModelo} pide esto. No lo pediste tú.`,
        s.razon_del_modelo ? [' Razón que dio: ', el('q', null, s.razon_del_modelo)] : ' No dio una razón.'),
      ...detalleDe(s)),
    el('div', { class: 'aprob-pie' },
      venc,
      el('span', { class: 'solo-lectores', id: 'aprob-ayuda-permitir' }, 'El botón Permitir una vez se activa un segundo después de abrir esta tarjeta.'),
      el('div', { class: 'aprob-botones' }, denegar, permitir)));
  dlg.setAttribute('aria-labelledby', 'aprob-titulo');
  dlg.setAttribute('aria-describedby', 'aprob-cuerpo');

  armado = setTimeout(() => {
    permitir.disabled = false;
    permitir.classList.remove('armando');
    permitir.setAttribute('aria-label', 'Permitir una vez');
  }, 1000);

  const tic = () => {
    const falta = (venceTs - Date.now()) / 1000;
    if (falta <= 0) {
      clearInterval(temporizador);
      venc.textContent = 'Venció el plazo. Se deniega sola.';
      decidir(false, 'La petición venció y se denegó.', { enviar: false });
      return;
    }
    venc.textContent = `Vence en ${mmss(falta)}. Si no decides, se deniega sola. Esc también deniega.`;
  };
  tic();
  temporizador = setInterval(tic, 1000);
}

// Una petición que el servidor resolvió por su cuenta (venció, otro cliente decidió): se retira.
export function retirar(id) {
  const i = cola.findIndex((c) => c.id === id);
  if (i >= 0) cola.splice(i, 1);
  if (actual && actual.id === id) {
    clearInterval(temporizador);
    clearTimeout(armado);
    siguiente();
  }
}

export function hayPendiente() {
  return !!actual;
}

export function estadoTurnoParaAprobacion(chatId) {
  const t = S.turnos.get(chatId);
  if (!t || !t.meta) return null;
  return { nombre: t.meta.nombre, modelo: t.meta.modelo };
}
