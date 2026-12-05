// Vista de chat: cabecera, mensajes, turno en vivo (stream), comparar, agente y compositor.
import { encolar, retirar, sincronizarPendientes } from './aprobacion.js';
import { borrar, get, patch, post, streamMensajes } from './api.js';
import { abrirAdjuntar } from './adjuntar.js';
import { confirmar } from './confirmar.js';
import { S, emitir, escuchar, nav, proveedorPorId, proyectoActual, refrescarEstado } from './estado.js';
import { pintarMd } from './md.js';
import { crearSelector, normalizarSeleccion, puntoSalud } from './selector.js';
import {
  anunciar, bloqueError, boton, copiarTexto, el, estadoVacio, guardarLocal, icono, interruptor,
  numero, poner, reemplazar, toast, vaciar,
} from './util.js';

let v = null; // referencias de la vista actual
let remoto = null; // sondeo de un turno que sigue en el servidor
const borradores = new Map();

const MODOS = [
  { id: 'chat', texto: 'Chat', icono: 'chat' },
  { id: 'agente', texto: 'Agente', icono: 'terminal' },
  { id: 'comparar', texto: 'Comparar', icono: 'columnas' },
];

const AYUDA_MODO = {
  chat: 'Ctrl+Enter envía. Enter hace un salto de línea.',
  agente: 'El agente puede leer archivos del proyecto. Cada escritura y cada comando te pide permiso.',
  comparar: 'La misma pregunta va a 2 o 3 modelos a la vez. Luego eliges cuál usar.',
};

// ---------- utilidades de mensajes ----------

const claveBorrador = () => S.chatId || `nuevo:${S.proyectoId}`;

function etiquetaModelo(proveedor, modelo) {
  const p = proveedorPorId(proveedor);
  return { nombre: p ? p.nombre : proveedor || 'Modelo', modelo: modelo || '' };
}

function textoUso(uso) {
  if (!uso) return '';
  const partes = [];
  if (uso.entrada != null) partes.push(`${numero(uso.entrada)} tokens de entrada`);
  if (uso.salida != null) partes.push(`${numero(uso.salida)} de salida`);
  return partes.join(' · ');
}

const ESTADOS_HERRAMIENTA = {
  pidiendo: ['Preparando', ''],
  esperando: ['Esperando tu permiso', 'pill-aviso'],
  corriendo: ['En curso', ''],
  ok: ['Hecho', 'pill-ok'],
  denegado: ['Denegada', 'pill-error'],
  error: ['Con error', 'pill-error'],
};

function filaHerramienta({ nombre, resumen, estado = 'pidiendo', args, salida }) {
  const pill = el('span', { class: 'pill' });
  const res = el('span', { class: 'herramienta-res' });
  const cuerpo = el('div', { class: 'herramienta-cuerpo' });
  const nodo = el('details', { class: 'herramienta' },
    el('summary', null, icono('derecha', 14), el('span', { class: 'herramienta-nombre' }, nombre), res, pill), cuerpo);
  const api = {
    nodo,
    estado,
    poner(nuevo, datos = {}) {
      if (datos.resumen !== undefined) resumen = datos.resumen;
      if (datos.salida !== undefined) salida = datos.salida;
      if (nuevo) api.estado = nuevo;
      const [txt, clase] = ESTADOS_HERRAMIENTA[api.estado] || [api.estado, ''];
      pill.className = `pill ${clase}`.trim();
      pill.textContent = txt;
      res.textContent = resumen || '';
      vaciar(cuerpo);
      if (args && Object.keys(args).length) {
        const txtArgs = Object.entries(args).map(([k, val]) => `${k}: ${typeof val === 'string' ? val : JSON.stringify(val)}`).join('\n');
        cuerpo.appendChild(el('pre', { 'aria-label': 'Argumentos' }, txtArgs.length > 1200 ? txtArgs.slice(0, 1200) + '\n…' : txtArgs));
      }
      if (salida) cuerpo.appendChild(el('pre', { 'aria-label': 'Salida' }, salida));
      if (!cuerpo.childNodes.length) cuerpo.appendChild(el('p', { class: 'ayuda' }, 'Sin más detalle.'));
    },
  };
  api.poner(estado);
  return api;
}

function notaSalto(d) {
  const de = d.de || '';
  const a = d.a || '';
  return el('div', { class: 'nota-turno', role: 'note' }, icono('salto', 18),
    el('div', null, el('strong', null, 'Salto automático. '), `${de} no respondió y Plan B siguió con ${a}.`,
      d.motivo ? el('span', null, ` ${d.motivo}`) : null));
}

function pieAsistente({ nombre, modelo, uso, texto, extra }) {
  const copiar = boton('Copiar', { clase: 'btn-plano btn-pequeno', icon: 'copiar', 'aria-label': 'Copiar la respuesta' });
  copiar.addEventListener('click', async () => {
    const ok = await copiarTexto(typeof texto === 'function' ? texto() : texto);
    toast(ok ? 'Respuesta copiada.' : 'No se pudo copiar. Selecciona el texto y usa Ctrl+C.', ok ? 'ok' : 'error');
  });
  const pie = el('div', { class: 'msg-pie' }, copiar);
  const u = textoUso(uso);
  if (u) pie.appendChild(el('span', null, u));
  if (extra) pie.appendChild(extra);
  void nombre;
  void modelo;
  return pie;
}

// ---------- columnas de comparación ----------

function crearColumna(indice, total) {
  const cab = el('div', { class: 'columna-cab' });
  const md = el('div', { class: 'md' });
  const cuerpo = el('div', { class: 'columna-cuerpo' }, md);
  const pie = el('div', { class: 'columna-pie' });
  const raiz = el('section', { class: 'columna', 'aria-label': `Respuesta ${indice + 1} de ${total}` }, cab, cuerpo, pie);
  return {
    indice, raiz, cab, md, cuerpo, pie,
    texto: '', meta: null, error: null, uso: null, estado: 'espera', salto: null,
  };
}

function pintarColumna(c) {
  const p = proveedorPorId(c.meta?.proveedor);
  const sub = c.error ? 'Con error' : c.estado === 'fin' ? 'Lista' : c.estado === 'espera' ? 'Esperando' : 'Escribiendo';
  reemplazar(c.cab,
    p ? puntoSalud(p) : null,
    el('strong', null, c.meta ? etiquetaModelo(c.meta.proveedor, c.meta.modelo).nombre : 'Modelo'),
    c.meta?.modelo ? el('span', { class: 'ayuda' }, c.meta.modelo) : null,
    el('span', { class: 'sub' }, sub));
  pintarMd(c.md, c.texto);
  c.raiz.querySelector('.columna-error')?.remove();
  if (c.error) c.cuerpo.appendChild(el('div', { class: 'columna-error' }, bloqueError(c.error)));
  if (c.salto && !c.cuerpo.querySelector('.nota-turno')) c.cuerpo.prepend(notaSalto(c.salto));
  c.raiz.setAttribute('aria-busy', c.estado === 'fin' || c.error ? 'false' : 'true');
}

function activarElegir(columnas, chatId, mensajeId, elegida) {
  columnas.forEach((c, k) => {
    vaciar(c.pie);
    const u = textoUso(c.uso);
    if (u) c.pie.appendChild(el('span', { class: 'ayuda' }, u));
    if (elegida != null) {
      c.raiz.dataset.elegida = String(k === elegida);
      if (k === elegida) c.pie.appendChild(el('span', { class: 'pill pill-ok' }, 'Respuesta elegida'));
      return;
    }
    if (!c.error && c.texto) {
      const b = boton('Usar esta respuesta', { clase: 'btn btn-suave btn-pequeno', icon: 'ok' });
      b.addEventListener('click', async () => {
        columnas.forEach((x) => x.pie.querySelectorAll('button').forEach((y) => { y.disabled = true; }));
        try {
          await post(`/api/chats/${encodeURIComponent(chatId)}/elegir`, { mensaje_id: mensajeId, columna: k });
        } catch (e) {
          toast(`${e.que || 'No se pudo elegir'}. ${e.como || ''}`.trim(), 'error', 7000);
          activarElegir(columnas, chatId, mensajeId, null);
          return;
        }
        activarElegir(columnas, chatId, mensajeId, k);
        anunciar(`Elegiste la respuesta de ${etiquetaModelo(c.meta?.proveedor, c.meta?.modelo).nombre}. La conversación sigue desde ahí.`);
        recargarChat();
      });
      c.pie.appendChild(b);
    }
  });
}

function nodoComparacionGuardada(m) {
  const alt = m.alternativas || [];
  const cols = alt.map((a, k) => {
    const c = crearColumna(k, alt.length);
    c.texto = a.texto || '';
    c.meta = { proveedor: a.proveedor, modelo: a.modelo };
    c.error = a.error || null;
    c.estado = 'fin';
    c.uso = a.uso || null;
    pintarColumna(c);
    return c;
  });
  const grid = el('div', { class: 'columnas', datos: { n: String(cols.length) } }, cols.map((c) => c.raiz));
  const elegida = typeof m.elegida === 'number' ? m.elegida : null;
  activarElegir(cols, m.chat_id || S.chatId, m.id, elegida);
  return el('div', { class: 'msg msg-asistente msg-comparar' },
    el('p', { class: 'comp-titulo' }, 'Misma pregunta a varios modelos. Elige cuál usar y la conversación sigue desde ahí.'), grid);
}

// ---------- mensajes guardados ----------

function nodoUsuario(m) {
  return el('div', { class: 'msg msg-usuario' }, el('div', { class: 'burbuja' }, m.contenido || ''));
}

function nodoAsistente(m) {
  const pendiente = Array.isArray(m.alternativas) && m.alternativas.length > 1 && !m.contenido && m.elegida == null;
  if (pendiente) return nodoComparacionGuardada(m);
  const e = etiquetaModelo(m.proveedor, m.modelo);
  const md = el('div', { class: 'md' });
  pintarMd(md, m.contenido || '');
  const art = el('article', { class: 'msg msg-asistente', 'aria-label': `Respuesta de ${e.nombre}` },
    el('div', { class: 'msg-meta' }, el('strong', null, e.nombre), e.modelo ? el('span', null, e.modelo) : null), md);
  for (const h of m.herramientas || []) {
    const f = filaHerramienta({ nombre: h.nombre, resumen: h.resultado_resumen, estado: h.estado || 'ok', args: h.args });
    art.insertBefore(f.nodo, md);
  }
  const alt = (m.alternativas || []).filter((_, k) => k !== m.elegida);
  let extra = null;
  if (m.contenido && Array.isArray(m.alternativas) && m.alternativas.length > 1) {
    extra = el('span', { class: 'ayuda' }, `Elegida entre ${m.alternativas.length} respuestas`);
  }
  art.appendChild(pieAsistente({ ...e, uso: m.uso, texto: m.contenido || '', extra }));
  if (alt.length && m.elegida != null) {
    art.appendChild(el('details', { class: 'herramienta' },
      el('summary', null, icono('derecha', 14), el('span', { class: 'herramienta-res' }, `Ver las otras ${alt.length} respuestas`)),
      el('div', { class: 'herramienta-cuerpo' }, ...alt.map((a) => el('div', null, el('p', { class: 'ayuda' }, `${etiquetaModelo(a.proveedor, a.modelo).nombre} · ${a.modelo || ''}`),
        el('pre', null, a.texto || (a.error ? a.error.que : '')))))));
  }
  return art;
}

function nodoMensaje(m) {
  if (m.rol === 'user') return nodoUsuario(m);
  if (m.rol === 'assistant') return nodoAsistente(m);
  return null;
}

// ---------- turno en vivo ----------

class Turno {
  constructor({ chatId, texto, modo, modelos, salto, adjuntos }) {
    this.chatId = chatId;
    this.texto = texto;
    this.modo = modo;
    this.modelos = modelos;
    this.salto = salto;
    this.adjuntos = adjuntos;
    this.estado = 'activo';
    this.items = [];
    this.cols = [];
    this.meta = null;
    this.uso = null;
    this.mensajeId = null;
    this.pendiente = false;
    this.cancelando = false;
    this.herramientaPendiente = null;
    this.construir();
  }

  construir() {
    this.nodo = el('div', { class: 'turno', role: 'group', 'aria-label': 'Turno actual' });
    this.nodo.appendChild(el('div', { class: 'msg msg-usuario' }, el('div', { class: 'burbuja' }, this.texto),
      this.adjuntos.length ? el('div', { class: 'adjuntos-msg' }, this.adjuntos.map((a) => el('span', { class: 'chip-adjunto chip-solo' }, el('span', null, a)))) : null));
    if (this.modo === 'comparar') {
      this.cols = this.modelos.map((m, k) => {
        const c = crearColumna(k, this.modelos.length);
        c.meta = { proveedor: m.proveedor, modelo: m.modelo };
        pintarColumna(c);
        return c;
      });
      this.grid = el('div', { class: 'columnas', datos: { n: String(this.cols.length) } }, this.cols.map((c) => c.raiz));
      this.nodo.appendChild(el('div', { class: 'msg msg-asistente msg-comparar' }, this.grid));
    } else {
      this.meta = etiquetaModelo(this.modelos[0]?.proveedor, this.modelos[0]?.modelo);
      this.metaNodo = el('div', { class: 'msg-meta' });
      this.cuerpo = el('div', { class: 'items', role: 'presentation' });
      this.espera = el('div', { class: 'escribiendo' }, el('span', { class: 'escribiendo-punto' }), el('span', { class: 'escribiendo-punto' }), el('span', { class: 'escribiendo-punto' }), el('span', { class: 'solo-lectores' }, 'Esperando respuesta'));
      this.asist = el('article', { class: 'msg msg-asistente', 'aria-busy': 'true', 'aria-label': 'Respuesta en curso' },
        this.metaNodo, this.cuerpo, this.espera);
      this.nodo.appendChild(this.asist);
      this.pintarMeta();
    }
  }

  pintarMeta() {
    if (!this.metaNodo) return;
    reemplazar(this.metaNodo, el('strong', null, this.meta.nombre), this.meta.modelo ? el('span', null, this.meta.modelo) : null);
  }

  itemTexto() {
    const ult = this.items[this.items.length - 1];
    if (ult && ult.tipo === 'texto') return ult;
    const md = el('div', { class: 'md' });
    const it = { tipo: 'texto', texto: '', md, sucio: false };
    this.items.push(it);
    this.cuerpo.appendChild(md);
    return it;
  }

  programar() {
    if (this.raf) return;
    this.raf = requestAnimationFrame(() => {
      this.raf = null;
      this.pintarSucios();
    });
  }

  pintarSucios() {
    const pegado = estaPegado();
    for (const it of this.items) {
      if (it.tipo === 'texto' && it.sucio) {
        pintarMd(it.md, it.texto);
        it.sucio = false;
      }
    }
    for (const c of this.cols) {
      if (c.sucio) {
        pintarColumna(c);
        c.sucio = false;
      }
    }
    if (pegado) irAlFinal();
  }

  onEvento(tipo, d) {
    if (tipo === 'inicio') {
      this.mensajeUsuarioId = d.mensaje_usuario_id;
      if (this.modo === 'comparar' && Array.isArray(d.modelos) && d.modelos.length) {
        d.modelos.forEach((m, k) => {
          if (this.cols[k]) {
            this.cols[k].meta = { proveedor: m.proveedor, modelo: m.modelo };
            this.cols[k].sucio = true;
          }
        });
      }
      anunciar('Plan B está respondiendo.');
    } else if (tipo === 'delta') {
      if (this.modo === 'comparar') {
        const c = this.cols[d.columna ?? 0];
        if (!c) return;
        c.texto += d.texto || '';
        c.estado = 'escribiendo';
        if (d.proveedor) c.meta = { proveedor: d.proveedor, modelo: d.modelo };
        c.sucio = true;
      } else {
        this.espera?.remove();
        const it = this.itemTexto();
        it.texto += d.texto || '';
        it.sucio = true;
        if (d.proveedor && (d.proveedor !== this.meta.proveedor || d.modelo !== this.meta.modelo)) {
          this.meta = { ...etiquetaModelo(d.proveedor, d.modelo), proveedor: d.proveedor };
          this.pintarMeta();
        }
        if (d.proveedor) this.meta.proveedor = d.proveedor;
      }
      this.programar();
    } else if (tipo === 'salto') {
      if (this.modo === 'comparar') {
        const c = this.cols[d.columna ?? 0];
        if (c) {
          c.salto = d;
          c.sucio = true;
        } else this.grid.parentNode.insertBefore(notaSalto(d), this.grid);
      } else {
        this.cuerpo.appendChild(notaSalto(d));
        this.cuerpo.appendChild(this.espera);
      }
      anunciar(`Salto automático: ${d.de || 'el modelo'} no respondió, sigue ${d.a || 'otro modelo'}.`);
      this.programar();
    } else if (tipo === 'uso') {
      if (this.modo === 'comparar' && this.cols[d.columna ?? 0]) this.cols[d.columna ?? 0].uso = d;
      else this.uso = d;
    } else if (tipo === 'herramienta') {
      this.espera?.remove();
      const f = filaHerramienta({ nombre: d.nombre, resumen: d.resumen, estado: 'pidiendo', args: d.args });
      this.items.push({ tipo: 'herramienta', id: d.id, fila: f });
      this.cuerpo.appendChild(f.nodo);
      this.herramientaPendiente = f;
      irAlFinalSiPegado();
    } else if (tipo === 'aprobacion') {
      this.herramientaPendiente?.poner('esperando');
      this.pendiente = true;
      encolar({ ...d, chat_id: this.chatId, modelo: this.meta, vence_en_s: d.vence_en_s ?? d.plazo_s });
      this.mostrarEstadoPendiente(true);
    } else if (tipo === 'herramienta_resultado') {
      const it = this.items.find((x) => x.tipo === 'herramienta' && x.id === d.id);
      const f = it ? it.fila : this.herramientaPendiente;
      f?.poner(d.estado === 'ok' ? 'ok' : d.estado === 'denegado' ? 'denegado' : 'error', { resumen: d.resumen, salida: d.salida_recortada });
      this.pendiente = false;
      this.mostrarEstadoPendiente(false);
      this.cuerpo.appendChild(this.espera);
      irAlFinalSiPegado();
    } else if (tipo === 'error') {
      this.espera?.remove();
      if (this.modo === 'comparar' && d.columna != null && this.cols[d.columna]) {
        this.cols[d.columna].error = d;
        this.cols[d.columna].estado = 'fin';
        this.cols[d.columna].sucio = true;
        this.programar();
      } else {
        this.cuerpo.appendChild(bloqueError(d));
        this.huboError = d;
      }
      anunciar(`Error: ${d.que}`);
    } else if (tipo === 'fin') {
      this.finalizar(d);
    }
  }

  mostrarEstadoPendiente(si) {
    if (this.asist) this.asist.dataset.pendiente = si ? 'true' : 'false';
  }

  finalizar(d) {
    if (this.estado === 'fin') return;
    this.estado = 'fin';
    this.mensajeId = d.mensaje_id;
    if (this.raf) cancelAnimationFrame(this.raf);
    this.raf = null;
    this.espera?.remove();
    for (const it of this.items) if (it.tipo === 'texto' && it.sucio) pintarMd(it.md, it.texto);
    if (this.modo === 'comparar') {
      this.cols.forEach((c) => {
        c.estado = 'fin';
        pintarColumna(c);
      });
      const alt = d.alternativas || [];
      alt.forEach((a, k) => {
        const c = this.cols[k];
        if (c && !c.texto && a.texto) c.texto = a.texto;
        if (c && a.error && !c.error) c.error = a.error;
        if (c) pintarColumna(c);
      });
      activarElegir(this.cols, this.chatId, d.mensaje_id, null);
      const ok = this.cols.filter((c) => !c.error && c.texto).length;
      anunciar(`Comparación lista: ${ok} de ${this.cols.length} modelos respondieron. Elige una respuesta.`);
    } else {
      this.asist.setAttribute('aria-busy', 'false');
      this.asist.setAttribute('aria-label', `Respuesta de ${this.meta.nombre}`);
      const textoTotal = () => this.items.filter((i) => i.tipo === 'texto').map((i) => i.texto).join('\n\n');
      let extra = null;
      if (d.razon === 'cancelado') extra = el('span', { class: 'pill' }, 'Detenida por ti');
      else if (d.razon && !['stop', 'fin', 'completo', 'end_turn', 'length'].includes(d.razon) && d.razon !== 'error') extra = el('span', { class: 'ayuda' }, `Motivo del fin: ${d.razon}`);
      if (d.razon === 'length') extra = el('span', { class: 'pill pill-aviso' }, 'Respuesta cortada por largo');
      if (!this.items.length && !this.huboError) this.cuerpo.appendChild(el('p', { class: 'ayuda' }, 'El modelo no devolvió texto.'));
      this.asist.appendChild(pieAsistente({ ...this.meta, uso: this.uso, texto: textoTotal, extra }));
      const t = textoTotal();
      if (t) anunciar(`Respuesta lista: ${t.replace(/\s+/g, ' ').slice(0, 180)}`);
    }
    irAlFinalSiPegado();
  }

  marcarPerdido() {
    this.estado = 'perdido';
  }
}

// ---------- scroll ----------

let pegado = true;

function estaPegado() {
  return pegado;
}

function irAlFinal() {
  if (!v) return;
  v.msgs.scrollTop = v.msgs.scrollHeight;
}

function irAlFinalSiPegado() {
  if (pegado) irAlFinal();
}

function actualizarPegado() {
  if (!v) return;
  const falta = v.msgs.scrollHeight - v.msgs.scrollTop - v.msgs.clientHeight;
  pegado = falta < 80;
  const hay = S.turnos.has(S.chatId) || !!remoto;
  v.irFinal.hidden = pegado || !hay;
}

// ---------- vista ----------

export function renderChat() {
  const raiz = document.getElementById('vista');
  detenerRemoto();
  normalizarSeleccion();
  vaciar(raiz);
  v = {};
  const cabeza = construirCabeza();
  v.msgs = el('div', { class: 'msgs', id: 'msgs' });
  v.interior = el('div', { class: 'msgs-interior' });
  v.msgs.appendChild(v.interior);
  v.irFinal = boton('Ir al final', { clase: 'btn btn-primario btn-pequeno ir-al-final', icon: 'bajar', hidden: true });
  v.irFinal.addEventListener('click', () => {
    pegado = true;
    irAlFinal();
    v.irFinal.hidden = true;
  });
  v.msgs.addEventListener('scroll', actualizarPegado, { passive: true });
  const comp = construirCompositor();
  v.msgs.appendChild(v.irFinal);
  raiz.append(cabeza, v.msgs, comp.nodo);
  pintarMensajes();
  actualizarModoUI();
  pegado = true;
  irAlFinal();
  revisarRemoto();
  // El tamaño del mensaje puede cambiar tras cargar fuentes o imágenes: reposiciona solo si seguía pegado.
  requestAnimationFrame(irAlFinalSiPegado);
}

function construirCabeza() {
  const proy = proyectoActual();
  const titulo = S.chat ? S.chat.titulo || 'Chat sin título' : 'Chat nuevo';
  const botonMenu = boton(null, { clase: 'btn-icono solo-estrecho', icon: 'menu', etiqueta: 'Abrir la barra lateral', id: 'abrir-lateral' });
  botonMenu.addEventListener('click', () => nav.abrirLateral());
  const tituloBtn = el('button', { type: 'button', class: 'titulo-chat', title: S.chat ? 'Renombrar el chat' : undefined }, titulo);
  const migas = el('span', { class: 'migas' }, el('button', { type: 'button' }, proy.nombre));
  migas.firstChild.addEventListener('click', () => nav.abrirProyecto(proy.id));
  if (proy.sensible) migas.appendChild(el('span', { class: 'chip-local' }, ' · ', icono('candado', 13), ' solo local'));
  const izq = el('div', { class: 'cabeza-izq' }, botonMenu, el('div', { class: 'cabeza-titulo' }, migas, tituloBtn));
  if (S.chat) {
    tituloBtn.addEventListener('click', () => renombrarEnLinea(tituloBtn));
    const acciones = el('div', { class: 'cabeza-acciones' },
      boton(null, { clase: 'btn-icono', icon: 'editar', etiqueta: 'Renombrar el chat', onclick: () => renombrarEnLinea(tituloBtn) }),
      boton(null, { clase: 'btn-icono', icon: 'papelera', etiqueta: 'Eliminar el chat', onclick: eliminarChat }));
    izq.appendChild(acciones);
  }
  v.selector = crearSelector();
  v.modos = el('div', { class: 'segmentos', role: 'radiogroup', 'aria-label': 'Modo' },
    MODOS.map((m) => {
      const b = el('button', { type: 'button', role: 'radio', 'aria-checked': S.modo === m.id ? 'true' : 'false', datos: { modo: m.id } }, icono(m.icono, 16), m.texto);
      b.addEventListener('click', () => cambiarModo(m.id));
      b.addEventListener('keydown', (e) => {
        const i = MODOS.findIndex((x) => x.id === S.modo);
        if (e.key === 'ArrowRight' || e.key === 'ArrowDown') {
          e.preventDefault();
          cambiarModo(MODOS[(i + 1) % 3].id, true);
        } else if (e.key === 'ArrowLeft' || e.key === 'ArrowUp') {
          e.preventDefault();
          cambiarModo(MODOS[(i + 2) % 3].id, true);
        }
      });
      return b;
    }));
  return el('header', { class: 'cabeza' }, izq, el('div', { class: 'cabeza-controles' }, v.selector.nodo, v.modos));
}

function cambiarModo(id, enfocar = false) {
  if (S.modo === id) return;
  S.modo = id;
  guardarLocal('modo', id);
  normalizarSeleccion();
  actualizarModoUI();
  if (enfocar) v.modos.querySelector(`[data-modo="${id}"]`)?.focus();
}

function actualizarModoUI() {
  if (!v) return;
  v.modos.querySelectorAll('button').forEach((b) => {
    const on = b.dataset.modo === S.modo;
    b.setAttribute('aria-checked', on ? 'true' : 'false');
    b.tabIndex = on ? 0 : -1;
  });
  v.selector.actualizar();
  const ancho = S.modo === 'comparar' || !!v.interior.querySelector('.msg-comparar');
  v.interior.classList.toggle('ancho', ancho);
  v.cajaCompositor.classList.toggle('ancho', ancho);
  v.ayudaNodo.classList.toggle('ancho', ancho);
  actualizarAyuda();
}

function actualizarAyuda() {
  if (!v) return;
  const sens = proyectoActual().sensible;
  const partes = [AYUDA_MODO[S.modo]];
  if (S.modo === 'comparar' && S.modelos.length < 2) partes.push('Elige al menos 2 modelos en el selector para comparar.');
  v.ayudaTexto.textContent = partes.join(' ');
  v.ayudaLocal.hidden = !sens;
}

function renombrarEnLinea(tituloBtn) {
  const campo = el('input', { class: 'campo titulo-editar', type: 'text', value: S.chat.titulo || '', 'aria-label': 'Título del chat', maxlength: '120' });
  tituloBtn.replaceWith(campo);
  campo.focus();
  campo.select();
  let hecho = false;
  const cerrar = async (guardar) => {
    if (hecho) return;
    hecho = true;
    const nuevo = campo.value.trim();
    if (guardar && nuevo && nuevo !== S.chat.titulo) {
      try {
        const c = await patch(`/api/chats/${encodeURIComponent(S.chatId)}`, { titulo: nuevo });
        S.chat.titulo = c?.titulo || nuevo;
        emitir('chats-cambiaron', S.proyectoId);
      } catch (e) {
        toast(`${e.que}. ${e.como || ''}`, 'error', 6000);
      }
    }
    renderChat();
  };
  campo.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      cerrar(true);
    } else if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      cerrar(false);
    }
  });
  campo.addEventListener('blur', () => cerrar(true));
}

async function eliminarChat() {
  const ok = await confirmar({
    titulo: '¿Eliminar este chat?',
    texto: `Se borra "${S.chat.titulo || 'Chat sin título'}" de Plan B. Los archivos de tu proyecto no se tocan.`,
    ok: 'Eliminar chat',
    cancelar: 'Conservar',
    peligro: true,
  });
  if (!ok) return;
  try {
    await borrar(`/api/chats/${encodeURIComponent(S.chatId)}`);
  } catch (e) {
    toast(`${e.que}. ${e.como || ''}`, 'error', 6000);
    return;
  }
  const pid = S.proyectoId;
  emitir('chats-cambiaron', pid);
  toast('Chat eliminado.', 'ok');
  nav.nuevoChat(pid);
}

function pintarMensajes() {
  vaciar(v.interior);
  const turno = S.turnos.get(S.chatId);
  const msgs = S.chat?.mensajes || [];
  const sinClaves = !(S.estado?.proveedores || []).some((p) => p.configurado);
  if (sinClaves) {
    v.interior.appendChild(estadoVacio({
      titulo: 'Todavía no hay ninguna clave configurada',
      porque: 'Plan B necesita al menos una clave (o Ollama corriendo en tu PC) para hablar con un modelo.',
      como: 'Agrega una clave gratuita en Ajustes y prueba su salud. Toma un minuto.',
      accion: boton('Abrir ajustes', { clase: 'btn btn-primario', icon: 'ajustes', onclick: () => nav.abrirAjustes() }),
    }));
    return;
  }
  if (!msgs.length && !turno) {
    const proy = proyectoActual();
    v.interior.appendChild(estadoVacio({
      titulo: S.chat ? 'Este chat está vacío' : `Chat nuevo en ${proy.nombre}`,
      porque: proy.sensible
        ? 'Este proyecto es sensible: solo responden modelos locales y nada sale de tu PC.'
        : 'Aún no hay mensajes. Plan B usa las instrucciones del proyecto y guarda la conversación en tu disco.',
      como: 'Escribe abajo y envía con Ctrl+Enter. Arriba puedes cambiar de modelo, pasar a Agente para tocar archivos o a Comparar para ver varios modelos lado a lado.',
    }));
    return;
  }
  for (const m of msgs) {
    const n = nodoMensaje(m);
    if (n) v.interior.appendChild(n);
  }
  if (turno) v.interior.appendChild(turno.nodo);
}

// ---------- compositor ----------

function construirCompositor() {
  const ta = el('textarea', {
    id: 'texto-mensaje',
    rows: '2',
    placeholder: S.modo === 'agente' ? 'Pide algo sobre el proyecto…' : 'Escribe tu mensaje…',
    'aria-label': 'Mensaje',
    'aria-describedby': 'ayuda-envio',
    spellcheck: 'true',
  });
  ta.value = borradores.get(claveBorrador()) || '';
  ta.addEventListener('input', () => {
    borradores.set(claveBorrador(), ta.value);
    actualizarBotonEnvio();
  });
  ta.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      enviar();
    }
  });

  v.ta = ta;
  v.adjuntosNodo = el('div', { class: 'compositor-adjuntos', hidden: true });
  v.btnAdjuntar = boton(null, { clase: 'btn-icono', icon: 'clip', etiqueta: 'Adjuntar archivos del proyecto', id: 'btn-adjuntar' });
  v.btnAdjuntar.addEventListener('click', () => {
    if (S.proyectoId === 'general') {
      toast('Los chats sin proyecto no tienen carpeta. Crea un proyecto para adjuntar archivos.', 'info', 6000);
      return;
    }
    abrirAdjuntar(() => pintarAdjuntos());
  });
  v.salto = interruptor({ id: 'salto-chat', etiqueta: 'Salto automático en este envío', activo: S.salto });
  v.salto.addEventListener('click', () => {
    S.salto = v.salto.getAttribute('aria-checked') === 'true';
  });
  v.btnEnviar = boton('Enviar', { clase: 'btn btn-primario', icon: 'enviar', id: 'btn-enviar', onclick: enviar });
  v.btnDetener = boton('Detener', { clase: 'btn btn-peligro', icon: 'detener', id: 'btn-detener', onclick: detener, hidden: true });

  v.cajaCompositor = el('div', { class: 'compositor-caja' }, v.adjuntosNodo, ta,
    el('div', { class: 'compositor-pie' }, v.btnAdjuntar,
      el('label', { class: 'salto-ctl', for: 'salto-chat' }, v.salto, 'Salto automático'),
      el('span', { class: 'espacio' }), v.btnEnviar, v.btnDetener));
  v.ayudaTexto = el('span', { id: 'ayuda-envio' });
  v.ayudaLocal = el('span', { class: 'chip-local' }, icono('candado', 13), 'Proyecto sensible: solo modelos locales');
  v.ayudaNodo = el('div', { class: 'compositor-ayuda' }, v.ayudaTexto, v.ayudaLocal);
  const nodo = el('form', { class: 'compositor', 'aria-label': 'Enviar mensaje' }, v.cajaCompositor, v.ayudaNodo);
  nodo.addEventListener('submit', (e) => {
    e.preventDefault();
    enviar();
  });
  pintarAdjuntos();
  actualizarBotonEnvio();
  return { nodo, ayuda: v.ayudaNodo };
}

export function pintarAdjuntos() {
  if (!v) return;
  vaciar(v.adjuntosNodo);
  v.adjuntosNodo.hidden = !S.adjuntos.length;
  for (const a of S.adjuntos) {
    const quitar = boton(null, { clase: 'btn-icono', icon: 'cerrar', etiqueta: `Quitar ${a}` });
    quitar.addEventListener('click', () => {
      S.adjuntos = S.adjuntos.filter((x) => x !== a);
      pintarAdjuntos();
    });
    v.adjuntosNodo.appendChild(el('span', { class: 'chip-adjunto' }, el('span', null, a), quitar));
  }
}

function hayTurno() {
  return S.turnos.has(S.chatId) || !!remoto;
}

function actualizarBotonEnvio() {
  if (!v) return;
  const ocupado = hayTurno();
  v.btnEnviar.hidden = ocupado;
  v.btnDetener.hidden = !ocupado;
  v.btnEnviar.disabled = !v.ta.value.trim();
}

async function detener() {
  const t = S.turnos.get(S.chatId);
  v.btnDetener.disabled = true;
  v.btnDetener.querySelector('span').textContent = 'Deteniendo…';
  try {
    await post(`/api/chats/${encodeURIComponent(S.chatId)}/cancelar`);
  } catch (e) {
    toast(`${e.que}. ${e.como || ''}`, 'error', 6000);
  }
  if (t) {
    t.cancelando = true;
    // Si el servidor no cierra el stream, se suelta la conexión local sin perder el turno guardado.
    setTimeout(() => {
      if (t.estado === 'activo' && t.abortar) t.abortar.abort();
    }, 5000);
  }
}

async function enviar() {
  if (!v || hayTurno()) return;
  const texto = v.ta.value.trim();
  if (!texto) return;
  if (!(S.estado?.proveedores || []).some((p) => p.configurado)) {
    toast('Agrega una clave en Ajustes antes de enviar.', 'error');
    return;
  }
  normalizarSeleccion();
  if (!S.modelos.length) {
    toast('Elige un modelo en el selector. Los modelos sin clave aparecen apagados.', 'error', 6000);
    return;
  }
  if (S.modo === 'comparar' && S.modelos.length < 2) {
    toast('Para comparar elige al menos 2 modelos en el selector.', 'error', 6000);
    return;
  }
  let chatId = S.chatId;
  v.btnEnviar.disabled = true;
  if (!chatId) {
    try {
      const c = await post(`/api/proyectos/${encodeURIComponent(S.proyectoId)}/chats`, {});
      chatId = c.id;
      S.chatId = chatId;
      S.chat = { ...c, mensajes: c.mensajes || [] };
      nav.fijarHash();
      emitir('chats-cambiaron', S.proyectoId);
    } catch (e) {
      toast(`${e.que}. ${e.como || ''}`, 'error', 7000);
      v.btnEnviar.disabled = false;
      return;
    }
  }
  const adjuntos = [...S.adjuntos];
  const turno = new Turno({ chatId, texto, modo: S.modo, modelos: S.modelos.map((m) => ({ ...m })), salto: S.salto, adjuntos });
  S.turnos.set(chatId, turno);
  borradores.delete(claveBorrador());
  borradores.delete(`nuevo:${S.proyectoId}`);
  v.ta.value = '';
  S.adjuntos = [];
  pintarAdjuntos();
  if (!S.chat.mensajes?.length && v.interior.querySelector('.vacio')) vaciar(v.interior);
  v.interior.appendChild(turno.nodo);
  v.interior.classList.toggle('ancho', S.modo === 'comparar');
  pegado = true;
  irAlFinal();
  actualizarBotonEnvio();
  v.cabeza?.setAttribute('aria-busy', 'true');
  correrTurno(turno);
}

async function correrTurno(turno) {
  turno.abortar = new AbortController();
  const cuerpo = {
    texto: turno.texto,
    modo: turno.modo,
    modelos: turno.modelos.map((m) => ({ proveedor: m.proveedor, modelo: m.modelo })),
    salto: turno.salto,
    adjuntos: turno.adjuntos,
  };
  let resultado = 'cortado';
  try {
    resultado = await streamMensajes(turno.chatId, cuerpo, (tipo, d) => turno.onEvento(tipo, d), { senal: turno.abortar.signal });
  } catch (e) {
    if (e && e.name === 'AbortError') resultado = 'cortado';
    else {
      turno.espera?.remove();
      const err = e && e.que ? e : { que: 'Se perdió la conexión con el servidor', por_que: String(e?.message || e), como: 'Revisa que Plan B siga abierto y vuelve a enviar.' };
      if (turno.modo === 'comparar') turno.grid.parentNode.appendChild(bloqueError(err));
      else turno.cuerpo.appendChild(bloqueError(err));
      anunciar(`Error: ${err.que}`);
      if (v && S.chatId === turno.chatId && !v.ta.value) {
        v.ta.value = turno.texto;
        borradores.set(claveBorrador(), turno.texto);
      }
      turno.estado = 'fin';
      S.turnos.delete(turno.chatId);
      if (v) actualizarBotonEnvio();
      return;
    }
  }
  if (turno.estado !== 'fin') {
    // El stream se cortó sin evento "fin": el servidor puede seguir trabajando.
    turno.espera?.remove();
    turno.marcarPerdido();
    S.turnos.delete(turno.chatId);
    if (S.chatId === turno.chatId && v) {
      turno.nodo.remove();
      await recargarChat();
      pintarMensajes();
      revisarRemoto();
    }
    return;
  }
  void resultado;
  S.turnos.delete(turno.chatId);
  // Si el turno terminó en error sin ninguna respuesta, el texto vuelve a la caja para reenviarlo.
  const huboTexto = turno.items.some((i) => i.tipo === 'texto' && i.texto) || turno.cols.some((c) => c.texto);
  if (turno.huboError && !huboTexto && v && S.chatId === turno.chatId && !v.ta.value) {
    v.ta.value = turno.texto;
    borradores.set(claveBorrador(), turno.texto);
  }
  if (v) actualizarBotonEnvio();
  recargarChat();
  emitir('chats-cambiaron', S.proyectoId);
  refrescarEstado();
}

// Recarga el chat guardado sin tocar lo que ya está en pantalla.
export async function recargarChat() {
  if (!S.chatId) return;
  const id = S.chatId;
  try {
    const c = await get(`/api/chats/${encodeURIComponent(id)}`);
    if (S.chatId !== id) return;
    S.chat = c;
    const t = v?.cabeza;
    void t;
    const titulo = document.querySelector('.titulo-chat');
    if (titulo && c.titulo) titulo.textContent = c.titulo;
    emitir('chats-cambiaron', S.proyectoId);
  } catch {
    /* el aviso de conexión ya lo mostró api.js */
  }
}

// ---------- reconexión a un turno en curso ----------

function turnoSigueEnServidor(c, aprobs) {
  if (typeof c.en_curso === 'boolean') return c.en_curso;
  if ((aprobs || []).some((a) => a.chat_id === c.id)) return true;
  const ult = (c.mensajes || [])[(c.mensajes || []).length - 1];
  return !!ult && ult.rol === 'user';
}

async function revisarRemoto() {
  if (!S.chatId || S.turnos.has(S.chatId)) return;
  const id = S.chatId;
  let aprobs = [];
  try {
    aprobs = (await get('/api/aprobaciones')) || [];
  } catch {
    aprobs = [];
  }
  if (S.chatId !== id || !v) return;
  sincronizarPendientes(aprobs, id);
  if (!turnoSigueEnServidor(S.chat, aprobs)) return;
  iniciarRemoto(id);
}

function iniciarRemoto(id) {
  if (remoto) return;
  const banner = el('div', { class: 'banner', role: 'status' },
    el('div', { class: 'escribiendo' }, el('span', { class: 'escribiendo-punto' }), el('span', { class: 'escribiendo-punto' }), el('span', { class: 'escribiendo-punto' })),
    el('p', null, 'Plan B sigue trabajando en este chat. Esta ventana se volvió a conectar y mostrará la respuesta cuando termine.'));
  v.interior.appendChild(banner);
  remoto = { id, banner, timer: null };
  actualizarBotonEnvio();
  anunciar('Este chat sigue respondiendo en el servidor. Te aviso cuando termine.');
  const ciclo = async () => {
    if (!remoto || remoto.id !== id) return;
    try {
      const [c, aprobs] = await Promise.all([get(`/api/chats/${encodeURIComponent(id)}`), get('/api/aprobaciones')]);
      if (!remoto || remoto.id !== id) return;
      sincronizarPendientes(aprobs, id);
      const vivas = new Set((aprobs || []).map((a) => a.id));
      void vivas;
      if (!turnoSigueEnServidor(c, aprobs)) {
        S.chat = c;
        detenerRemoto();
        pintarMensajes();
        actualizarBotonEnvio();
        irAlFinalSiPegado();
        emitir('chats-cambiaron', S.proyectoId);
        refrescarEstado();
        const ult = (c.mensajes || []).slice(-1)[0];
        if (ult?.rol === 'assistant') anunciar(`Respuesta lista: ${(ult.contenido || '').replace(/\s+/g, ' ').slice(0, 180)}`);
        return;
      }
    } catch {
      /* se reintenta en el próximo ciclo */
    }
    if (remoto) remoto.timer = setTimeout(ciclo, 1500);
  };
  remoto.timer = setTimeout(ciclo, 800);
}

export function detenerRemoto() {
  if (!remoto) return;
  clearTimeout(remoto.timer);
  remoto.banner?.remove();
  remoto = null;
}

export function enviarTexto(texto) {
  if (v?.ta) {
    v.ta.value = texto;
    v.ta.dispatchEvent(new Event('input'));
    v.ta.focus();
  }
}

export function enfocarCompositor() {
  v?.ta?.focus();
}

export function refrescarSelector() {
  if (v) {
    normalizarSeleccion();
    v.selector.actualizar();
    actualizarAyuda();
  }
}

escuchar('aprobacion-resuelta', ({ id, permitir }) => {
  void id;
  const t = S.turnos.get(S.chatId);
  if (t && t.herramientaPendiente && t.herramientaPendiente.estado === 'esperando') {
    t.herramientaPendiente.poner(permitir ? 'corriendo' : 'denegado');
  }
});
escuchar('estado-cambio', () => refrescarSelector());
escuchar('seleccion', () => {
  if (v) {
    actualizarAyuda();
  }
});
void retirar;
