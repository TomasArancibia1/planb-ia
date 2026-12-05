// Arranque de Plan B: carga el estado, decide si hay onboarding, enruta y atiende los atajos.
// Depende solo del contrato HTTP; nunca guarda claves ni tokens en el navegador.
import { guardarInstalador, renderAjustes } from './js/ajustes.js';
import { encolar, sincronizarPendientes } from './js/aprobacion.js';
import { cargarEstado, get } from './js/api.js';
import { abrirBuscar } from './js/buscar.js';
import { detenerRemoto, renderChat } from './js/chat.js';
import { renderConectores } from './js/conectores.js';
import { S, emitir, nav } from './js/estado.js';
import { marcarOnboardingHecho, mostrarOnboarding, onboardingPendiente } from './js/onboarding.js';
import { ocultarPantalla, pantallaSesionCaida, pantallaSinConexion } from './js/pantallas.js';
import { renderProyecto } from './js/proyecto.js';
import { normalizarSeleccion, restaurarSeleccion } from './js/selector.js';
import { cargarChats, iniciarLateral, renderLateral } from './js/sidebar.js';
import { bloqueError, boton, el, leerLocal, guardarLocal, reemplazar, toast } from './js/util.js';

const VERSION_SW = '/sw.js';
let ignorarHash = false;
let fallosSeguidos = 0;

// ---------- navegación ----------

function fijarHash() {
  let h = '#/';
  if (S.vista === 'ajustes') h = '#/ajustes';
  else if (S.vista === 'conectores') h = '#/conectores';
  else if (S.vista === 'proyecto') h = `#/proyecto/${encodeURIComponent(S.proyectoId)}`;
  else if (S.chatId) h = `#/chat/${encodeURIComponent(S.proyectoId)}/${encodeURIComponent(S.chatId)}`;
  else h = `#/nuevo/${encodeURIComponent(S.proyectoId)}`;
  if (location.hash !== h) {
    ignorarHash = true;
    history.pushState(null, '', h);
    setTimeout(() => {
      ignorarHash = false;
    }, 0);
  }
}

function abrirLateral() {
  document.getElementById('lateral').classList.add('abierto');
  document.getElementById('velo').hidden = false;
  document.getElementById('lateral').querySelector('#nuevo-chat')?.focus();
}

function cerrarLateral() {
  document.getElementById('lateral').classList.remove('abierto');
  document.getElementById('velo').hidden = true;
}

function alMostrar(titulo) {
  document.title = titulo ? `${titulo} · Plan B` : 'Plan B';
  cerrarLateral();
  renderLateral();
  document.getElementById('principal').scrollTop = 0;
}

async function abrirChat(chatId, proyectoId) {
  detenerRemoto();
  S.vista = 'chat';
  S.chatId = chatId;
  if (proyectoId) S.proyectoId = proyectoId;
  S.adjuntos = [];
  const vista = document.getElementById('vista');
  try {
    const c = await get(`/api/chats/${encodeURIComponent(chatId)}`);
    if (S.chatId !== chatId) return;
    S.chat = c;
    if (!proyectoId && c.proyecto_id) S.proyectoId = c.proyecto_id;
  } catch (e) {
    S.chat = null;
    S.chatId = null;
    reemplazar(vista, el('div', { class: 'vacio' }, bloqueError(e, { reintentar: () => abrirChat(chatId, proyectoId) }),
      el('div', { class: 'fila' }, boton('Abrir un chat nuevo', { clase: 'btn', onclick: () => nav.nuevoChat(S.proyectoId) }))));
    alMostrar('Chat no disponible');
    return;
  }
  S.expandidos.add(S.proyectoId);
  guardarLocal('ultimo', { proyecto: S.proyectoId, chat: chatId });
  if (!S.chatsPorProyecto[S.proyectoId]) await cargarChats(S.proyectoId);
  renderChat();
  fijarHash();
  alMostrar(S.chat.titulo);
}

function nuevoChat(proyectoId = 'general') {
  detenerRemoto();
  S.vista = 'chat';
  S.proyectoId = proyectoId;
  S.chatId = null;
  S.chat = null;
  S.adjuntos = [];
  S.expandidos.add(proyectoId);
  if (!S.chatsPorProyecto[proyectoId]) cargarChats(proyectoId).then(renderLateral);
  renderChat();
  fijarHash();
  alMostrar('Chat nuevo');
  document.getElementById('texto-mensaje')?.focus();
}

async function abrirProyecto(id, archivo) {
  detenerRemoto();
  S.vista = 'proyecto';
  S.proyectoId = id;
  S.chatId = null;
  S.chat = null;
  S.expandidos.add(id);
  fijarHash();
  alMostrar('Proyecto');
  await renderProyecto(id, archivo);
  document.getElementById('principal').focus({ preventScroll: true });
}

function abrirAjustes(seccion) {
  detenerRemoto();
  S.vista = 'ajustes';
  S.chatId = null;
  S.chat = null;
  fijarHash();
  alMostrar('Ajustes');
  renderAjustes(seccion);
  document.getElementById('principal').focus({ preventScroll: true });
}

function abrirConectores(seccion) {
  detenerRemoto();
  S.vista = 'conectores';
  S.chatId = null;
  S.chat = null;
  fijarHash();
  alMostrar('Conectores');
  renderConectores(seccion);
  document.getElementById('principal').focus({ preventScroll: true });
}

Object.assign(nav, { abrirChat, nuevoChat, abrirProyecto, abrirAjustes, abrirConectores, abrirBuscar, abrirLateral, cerrarLateral, fijarHash });

function enrutar() {
  const partes = location.hash.replace(/^#\/?/, '').split('/').map(decodeURIComponent);
  if (partes[0] === 'ajustes') return abrirAjustes();
  if (partes[0] === 'conectores') return abrirConectores();
  if (partes[0] === 'proyecto' && partes[1]) return abrirProyecto(partes[1]);
  if (partes[0] === 'chat' && partes[2]) return abrirChat(partes[2], partes[1]);
  if (partes[0] === 'nuevo' && partes[1]) return nuevoChat(partes[1]);
  const ult = leerLocal('ultimo');
  if (ult && ult.chat && S.proyectos.concat([{ id: 'general' }]).some((p) => p.id === ult.proyecto)) return abrirChat(ult.chat, ult.proyecto);
  return nuevoChat('general');
}

// ---------- arranque ----------

async function cargarTodo() {
  S.estado = await cargarEstado();
  const [config, proyectos] = await Promise.all([get('/api/config'), get('/api/proyectos')]);
  S.config = config;
  S.proyectos = proyectos;
  S.salto = config.salto_automatico !== false;
  if (config.tema) window.PlanBTema?.aplicar(config.tema);
  S.modo = leerLocal('modo', 'chat');
  if (!['chat', 'agente', 'comparar'].includes(S.modo)) S.modo = 'chat';
  restaurarSeleccion();
  normalizarSeleccion();
}

async function iniciar() {
  try {
    await cargarTodo();
  } catch (e) {
    if (e.codigo === 'sesion') pantallaSesionCaida();
    else pantallaSinConexion(iniciar);
    return;
  }
  document.getElementById('carga').hidden = true;
  iniciarLateral();
  if (onboardingPendiente() && leerLocal('onboarding') !== 'hecho') {
    mostrarOnboarding(async (proyecto) => {
      await cargarTodo();
      ocultarPantalla();
      marcarOnboardingHecho();
      renderLateral();
      if (proyecto) {
        S.expandidos.add(proyecto.id);
        nuevoChat(proyecto.id);
      } else nuevoChat('general');
    });
    return;
  }
  ocultarPantalla();
  await Promise.all(listaInicial());
  renderLateral();
  await enrutar();
  const aprobs = await get('/api/aprobaciones').catch(() => []);
  sincronizarPendientes(aprobs);
  if (aprobs.length && !S.chatId) {
    const a = aprobs[0];
    if (a.chat_id) await abrirChat(a.chat_id);
  }
}

function listaInicial() {
  return [cargarChats('general'), ...S.proyectos.slice(0, 6).map((p) => cargarChats(p.id))];
}

// ---------- eventos globales ----------

window.addEventListener('planb:sesion-caida', pantallaSesionCaida, { once: false });

window.addEventListener('hashchange', () => {
  if (ignorarHash) return;
  enrutar();
});

document.getElementById('velo').addEventListener('click', cerrarLateral);

// El enlace "Saltar al contenido" no cambia el hash: la ruta de la página vive ahí.
document.querySelector('.saltar').addEventListener('click', (e) => {
  e.preventDefault();
  document.getElementById('principal').focus();
});

document.addEventListener('keydown', (e) => {
  if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === 'k') {
    e.preventDefault();
    abrirBuscar();
  } else if (e.key === 'Escape') {
    if (document.getElementById('lateral').classList.contains('abierto')) cerrarLateral();
  }
});

window.addEventListener('beforeinstallprompt', (e) => {
  e.preventDefault();
  guardarInstalador(e);
});

// Mantiene la salud al día y detecta si el servidor se cayó mientras la página sigue abierta.
setInterval(async () => {
  if (document.hidden || !S.estado) return;
  try {
    const e = await cargarEstado();
    S.estado = e;
    fallosSeguidos = 0;
    emitir('estado-cambio');
    if (e.hoy?.pendientes_aprobacion > 0) {
      const aprobs = await get('/api/aprobaciones').catch(() => []);
      sincronizarPendientes(aprobs);
    }
  } catch (err) {
    if (err.codigo === 'sin_conexion' && ++fallosSeguidos >= 3) pantallaSinConexion(() => location.reload());
  }
}, 30000);

// ---------- service worker ----------

if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register(VERSION_SW, { scope: '/' }).catch(() => {
      /* sin service worker la app funciona igual, solo sin la copia para abrir sin conexión */
    });
  });
}

iniciar();
void encolar;
void toast;
