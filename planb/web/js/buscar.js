// Paleta de búsqueda (Ctrl+K) sobre archivos y chats de todos los proyectos.
import { get } from './api.js';
import { S, nav } from './estado.js';
import { fragmentoConMarcas } from './md.js';
import { anunciar, bloqueError, debounce, el, icono, reemplazar } from './util.js';

export function abrirBuscar() {
  const dlg = document.getElementById('dlg-buscar');
  if (dlg.open) {
    dlg.querySelector('input')?.focus();
    return;
  }
  const entrada = el('input', {
    type: 'text',
    inputmode: 'search',
    enterkeyhint: 'search',
    id: 'buscar-q',
    role: 'combobox',
    'aria-expanded': 'true',
    'aria-controls': 'buscar-lista',
    'aria-autocomplete': 'list',
    'aria-label': 'Buscar en archivos y chats',
    placeholder: 'Buscar en archivos y chats…',
    autocomplete: 'off',
    spellcheck: 'false',
  });
  const soloEste = el('input', { type: 'checkbox', id: 'buscar-solo', disabled: S.proyectoId === 'general' });
  const lista = el('div', { class: 'buscar-resultados', id: 'buscar-lista', role: 'listbox', 'aria-label': 'Resultados' });
  let resultados = [];
  let activo = -1;
  let ticket = 0;

  const mensaje = (titulo, texto) => reemplazar(lista, el('div', { class: 'vacio' }, el('h2', { class: 'vacio-titulo' }, titulo), el('p', { class: 'vacio-texto' }, texto)));
  mensaje('Busca en todos tus proyectos', 'Escribe al menos 2 letras. Se buscan archivos del índice y el texto de tus chats; "accion" también encuentra "acción".');

  const marcar = (i) => {
    activo = i;
    lista.querySelectorAll('[role="option"]').forEach((o, k) => o.setAttribute('aria-selected', k === i ? 'true' : 'false'));
    const o = lista.querySelectorAll('[role="option"]')[i];
    if (o) {
      entrada.setAttribute('aria-activedescendant', o.id);
      o.scrollIntoView({ block: 'nearest' });
    } else entrada.removeAttribute('aria-activedescendant');
  };

  const abrir = (r) => {
    dlg.close();
    if (r.tipo === 'chat') nav.abrirChat(r.chat_id, r.proyecto_id);
    else nav.abrirProyecto(r.proyecto_id, r.ruta);
  };

  const buscar = async () => {
    const q = entrada.value.trim();
    const mio = ++ticket;
    if (q.length < 2) {
      resultados = [];
      mensaje('Busca en todos tus proyectos', 'Escribe al menos 2 letras. Se buscan archivos del índice y el texto de tus chats; "accion" también encuentra "acción".');
      return;
    }
    try {
      const url = `/api/buscar?q=${encodeURIComponent(q)}${soloEste.checked ? `&proyecto=${encodeURIComponent(S.proyectoId)}` : ''}`;
      const r = await get(url);
      if (mio !== ticket) return;
      resultados = r;
      if (!r.length) {
        mensaje(`Sin resultados para "${q}"`, 'Puede que el archivo aún no esté en el índice. Abre el panel del proyecto y pulsa Reindexar, o prueba con otra palabra.');
        anunciar('Sin resultados.');
        return;
      }
      reemplazar(lista, ...r.map((x, k) => {
        const proy = S.proyectos.find((p) => p.id === x.proyecto_id);
        const b = el('button', { type: 'button', class: 'resultado', role: 'option', id: `res-${k}`, 'aria-selected': 'false', tabindex: '-1' },
          el('span', { class: 'resultado-cab' }, icono(x.tipo === 'chat' ? 'chat' : 'archivo', 16), x.titulo || x.ruta || 'Sin título',
            el('small', null, `${x.tipo === 'chat' ? 'Chat' : 'Archivo'} · ${proy ? proy.nombre : x.proyecto_id === 'general' ? 'General' : x.proyecto_id}`)),
          el('span', { class: 'resultado-frag' }, fragmentoConMarcas(x.fragmento)));
        b.addEventListener('click', () => abrir(x));
        b.addEventListener('mousemove', () => activo !== k && marcar(k));
        return b;
      }));
      marcar(0);
      anunciar(`${r.length} resultados.`);
    } catch (e) {
      if (mio === ticket) reemplazar(lista, bloqueError(e, { reintentar: buscar }));
    }
  };
  const lento = debounce(buscar, 180);
  entrada.addEventListener('input', lento);
  soloEste.addEventListener('change', buscar);
  entrada.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown' && resultados.length) {
      e.preventDefault();
      marcar((activo + 1) % resultados.length);
    } else if (e.key === 'ArrowUp' && resultados.length) {
      e.preventDefault();
      marcar((activo - 1 + resultados.length) % resultados.length);
    } else if (e.key === 'Enter' && resultados[activo]) {
      e.preventDefault();
      abrir(resultados[activo]);
    }
  });

  reemplazar(dlg,
    el('div', { class: 'buscar-campo' }, icono('search', 20), entrada),
    el('div', { class: 'buscar-filtros' }, soloEste, el('label', { for: 'buscar-solo' }, `Solo en ${S.proyectoId === 'general' ? 'este proyecto (elige uno primero)' : 'el proyecto actual'}`)),
    lista,
    el('div', { class: 'buscar-pie' }, el('span', null, el('kbd', null, '↑'), ' ', el('kbd', null, '↓'), ' para moverte'), el('span', null, el('kbd', null, 'Enter'), ' para abrir'), el('span', null, el('kbd', null, 'Esc'), ' para cerrar')));
  dlg.showModal();
  entrada.focus();
}
