// Árbol de archivos del proyecto con carga perezosa: cada carpeta pide sus hijos al abrirse.
import { get } from './api.js';
import { bloqueError, bytes, el, icono } from './util.js';

export function crearArbol({ proyectoId, alElegirArchivo, esElegido = () => false, etiquetaArchivo = 'Abrir' }) {
  const raiz = el('ul', { class: 'arbol', role: 'tree', 'aria-label': 'Archivos del proyecto' });

  async function cargar(ul, ruta) {
    const aviso = el('li', { class: 'ayuda', role: 'none' }, 'Cargando…');
    ul.appendChild(aviso);
    try {
      const items = await get(`/api/proyectos/${encodeURIComponent(proyectoId)}/arbol?ruta=${encodeURIComponent(ruta)}`);
      aviso.remove();
      if (!items.length) {
        ul.appendChild(el('li', { class: 'ayuda', role: 'none' }, ruta ? 'Carpeta vacía.' : 'Esta carpeta no tiene archivos visibles. Plan B oculta lo que está en .gitignore y los archivos con secretos.'));
        return;
      }
      const orden = [...items].sort((a, b) => (a.tipo === b.tipo ? a.nombre.localeCompare(b.nombre, 'es') : a.tipo === 'dir' ? -1 : 1));
      for (const it of orden) ul.appendChild(nodo(it, ruta ? `${ruta}/${it.nombre}` : it.nombre));
    } catch (e) {
      aviso.replaceWith(el('li', { role: 'none' }, bloqueError(e, { reintentar: () => { ul.textContent = ''; cargar(ul, ruta); } })));
    }
  }

  function nodo(it, ruta) {
    const li = el('li', { role: 'none' });
    if (it.tipo === 'dir') {
      const hijos = el('ul', { class: 'arbol', role: 'group', hidden: true });
      const chev = icono('derecha', 14);
      chev.classList.add('icono-chev');
      const b = el('button', { type: 'button', class: 'arbol-nodo', role: 'treeitem', 'aria-expanded': 'false' },
        chev, icono('carpeta', 16), el('span', { class: 'arbol-nombre' }, it.nombre));
      let cargado = false;
      b.addEventListener('click', () => {
        const abre = b.getAttribute('aria-expanded') !== 'true';
        b.setAttribute('aria-expanded', abre ? 'true' : 'false');
        hijos.hidden = !abre;
        if (abre && !cargado) {
          cargado = true;
          cargar(hijos, ruta);
        }
      });
      li.append(b, hijos);
    } else {
      const b = el('button', { type: 'button', class: 'arbol-nodo', role: 'treeitem', 'aria-selected': esElegido(ruta) ? 'true' : 'false', 'aria-label': `${etiquetaArchivo} ${ruta}` },
        el('span', { class: 'arbol-hueco' }), icono('archivo', 16), el('span', { class: 'arbol-nombre' }, it.nombre), el('span', { class: 'arbol-tam' }, bytes(it.tamano)));
      b.addEventListener('click', () => {
        alElegirArchivo(ruta, b);
      });
      li.appendChild(b);
    }
    return li;
  }

  cargar(raiz, '');
  return raiz;
}
