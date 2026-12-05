// Barra lateral: proyectos, sus chats, búsqueda y resumen de salud.
import { get } from './api.js';
import { S, emitir, escuchar, nav, refrescarEstado, saludDe } from './estado.js';
import { boton, el, fechaRelativa, icono, leerLocal, guardarLocal, reemplazar } from './util.js';

const GENERAL = { id: 'general', nombre: 'General', sensible: false };

export function listaProyectos() {
  return [GENERAL, ...S.proyectos.filter((p) => p.id !== 'general')];
}

export async function cargarChats(pid) {
  try {
    const lista = await get(`/api/proyectos/${encodeURIComponent(pid)}/chats`);
    S.chatsPorProyecto[pid] = [...lista].sort((a, b) => String(b.ts || '').localeCompare(String(a.ts || '')));
  } catch {
    S.chatsPorProyecto[pid] = S.chatsPorProyecto[pid] || [];
  }
}

export function iniciarLateral() {
  const guardados = leerLocal('expandidos');
  if (Array.isArray(guardados)) S.expandidos = new Set(guardados);
  document.getElementById('nuevo-chat').append(icono('plus', 18), el('span', null, 'Chat nuevo'));
  document.getElementById('nuevo-chat').addEventListener('click', () => nav.nuevoChat(S.proyectoId));
  const buscar = document.getElementById('abrir-buscar');
  buscar.append(icono('search', 18), el('span', null, 'Buscar'), el('kbd', null, 'Ctrl K'));
  buscar.addEventListener('click', () => nav.abrirBuscar());
  const conectores = document.getElementById('ir-conectores');
  conectores.append(icono('enchufe', 18), el('span', null, 'Conectores'));
  conectores.addEventListener('click', () => nav.abrirConectores());
  const ajustes = document.getElementById('ir-ajustes');
  ajustes.append(icono('ajustes', 18), el('span', null, 'Ajustes'));
  ajustes.addEventListener('click', () => nav.abrirAjustes());
  document.getElementById('resumen-salud').addEventListener('click', () => nav.abrirAjustes('sec-salud'));
  const cerrar = document.getElementById('cerrar-lateral');
  cerrar.append(icono('cerrar', 18));
  cerrar.addEventListener('click', () => nav.cerrarLateral());
  escuchar('chats-cambiaron', async (pid) => {
    await cargarChats(pid || S.proyectoId);
    renderLateral();
  });
  escuchar('proyectos-cambiaron', renderLateral);
  escuchar('estado-cambio', pintarResumenSalud);
  escuchar('config-cambio', pintarResumenSalud);
  // El estado de los proveedores cambia solo (cooldowns, pruebas, cuotas): se relee cada minuto
  // y al volver a la pestaña, para que el contador no quede congelado en un estado viejo.
  let ultimo = Date.now();
  const releer = () => {
    if (document.visibilityState !== 'visible') return;
    ultimo = Date.now();
    refrescarEstado();
  };
  setInterval(() => { if (Date.now() - ultimo >= 55000) releer(); }, 15000);
  document.addEventListener('visibilitychange', () => { if (Date.now() - ultimo >= 20000) releer(); });
  window.addEventListener('focus', () => { if (Date.now() - ultimo >= 20000) releer(); });
}

export function pintarResumenSalud() {
  const nodo = document.getElementById('resumen-salud');
  const provs = (S.estado?.proveedores || []).filter((p) => p.configurado);
  // «Listo» = puede responder ahora: sano o con un aviso leve (lento, o la última llamada falló una vez).
  // Solo cuenta como no listo el que está caído o en pausa.
  const buenos = provs.filter((p) => ['ok', 'aviso'].includes(saludDe(p).nivel)).length;
  nodo.textContent = '';
  if (!provs.length) {
    nodo.append(el('span', { class: 'punto punto-sin', role: 'img', 'aria-label': 'Sin proveedores' }), el('span', null, 'Sin claves configuradas'));
    return;
  }
  const clase = buenos === provs.length ? 'punto' : buenos === 0 ? 'punto punto-caido' : 'punto punto-aviso';
  nodo.append(el('span', { class: clase, role: 'img', 'aria-label': buenos === provs.length ? 'Todo en orden' : 'Hay proveedores con fallas' }),
    el('span', null, `${buenos} de ${provs.length} proveedores listos`));
}

export function renderLateral() {
  const cont = document.getElementById('proyectos');
  const proyectos = listaProyectos();
  const foco = document.activeElement?.classList?.contains('proy-toggle') ? document.activeElement.getAttribute('aria-controls') : null;
  reemplazar(cont, ...proyectos.map((p) => {
    const abierto = S.expandidos.has(p.id);
    const toggle = el('button', { type: 'button', class: 'proy-toggle', 'aria-expanded': abierto ? 'true' : 'false', 'aria-controls': `chats-${p.id}` },
      (() => { const c = icono('derecha', 14); c.classList.add('icono-chev'); return c; })(),
      icono(p.id === 'general' ? 'chat' : 'carpeta', 16),
      el('span', { class: 'proy-nombre' }, p.nombre),
      p.sensible ? el('span', { class: 'etiqueta-local', title: 'Sensible: solo modelos locales' }, icono('candado', 14), el('span', { class: 'solo-lectores' }, 'Sensible, solo local')) : null);
    toggle.addEventListener('click', async () => {
      if (S.expandidos.has(p.id)) S.expandidos.delete(p.id);
      else {
        S.expandidos.add(p.id);
        if (!S.chatsPorProyecto[p.id]) await cargarChats(p.id);
      }
      guardarLocal('expandidos', [...S.expandidos]);
      renderLateral();
    });
    const acciones = el('div', { class: 'proy-acciones' },
      boton(null, { clase: 'btn-icono', icon: 'plus', etiqueta: `Chat nuevo en ${p.nombre}`, onclick: () => nav.nuevoChat(p.id) }),
      boton(null, { clase: 'btn-icono', icon: 'ajustes', etiqueta: `Panel del proyecto ${p.nombre}`, onclick: () => nav.abrirProyecto(p.id) }));
    const chats = S.chatsPorProyecto[p.id];
    const ul = el('ul', { class: 'chats-lista', id: `chats-${p.id}`, hidden: !abierto });
    if (abierto) {
      if (!chats) ul.appendChild(el('li', { class: 'lista-vacia' }, 'Cargando…'));
      else if (!chats.length) ul.appendChild(el('li', { class: 'lista-vacia' }, 'Sin chats todavía. Pulsa + para empezar uno.'));
      else {
        for (const c of chats) {
          const actual = S.chatId === c.id && S.vista === 'chat';
          const b = el('button', { type: 'button', class: 'chat-item', 'aria-current': actual ? 'true' : undefined, title: c.resumen || c.titulo },
            el('span', { class: 'chat-titulo' }, c.titulo || 'Chat sin título'), el('span', { class: 'chat-fecha' }, fechaRelativa(c.ts)));
          b.addEventListener('click', () => nav.abrirChat(c.id, p.id));
          ul.appendChild(el('li', null, b));
        }
      }
    }
    return el('div', { class: 'proy' }, el('div', { class: 'proy-fila' }, toggle, acciones), ul);
  }));
  if (foco) cont.querySelector(`[aria-controls="${foco}"]`)?.focus();
  pintarResumenSalud();
}

export async function asegurarChats(pid) {
  if (!S.chatsPorProyecto[pid]) await cargarChats(pid);
  S.expandidos.add(pid);
  emitir('proyectos-cambiaron');
}
