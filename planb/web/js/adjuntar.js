// Diálogo para adjuntar archivos del proyecto al próximo mensaje.
import { crearArbol } from './arbol.js';
import { S } from './estado.js';
import { boton, el, reemplazar } from './util.js';

export function abrirAdjuntar(alCerrar) {
  const dlg = document.getElementById('dlg-adjuntar');
  const elegidos = new Set(S.adjuntos);
  const contador = el('span', { class: 'ayuda', role: 'status' });
  const pintarContador = () => {
    contador.textContent = elegidos.size ? `${elegidos.size} archivo${elegidos.size === 1 ? '' : 's'} elegido${elegidos.size === 1 ? '' : 's'}` : 'Ningún archivo elegido';
  };
  pintarContador();
  const arbol = crearArbol({
    proyectoId: S.proyectoId,
    etiquetaArchivo: 'Adjuntar',
    esElegido: (r) => elegidos.has(r),
    alElegirArchivo: (ruta, b) => {
      if (elegidos.has(ruta)) elegidos.delete(ruta);
      else if (elegidos.size >= 8) return;
      else elegidos.add(ruta);
      b.setAttribute('aria-selected', elegidos.has(ruta) ? 'true' : 'false');
      pintarContador();
    },
  });
  const cerrar = boton(null, { clase: 'btn-icono', icon: 'cerrar', etiqueta: 'Cerrar', onclick: () => dlg.close() });
  const listo = boton('Adjuntar', { clase: 'btn btn-primario', onclick: () => {
    S.adjuntos = [...elegidos];
    dlg.close();
    alCerrar?.();
  } });
  reemplazar(dlg,
    el('div', { class: 'dlg-cab' }, el('h2', { id: 'adj-titulo' }, 'Adjuntar archivos del proyecto'), cerrar),
    el('div', { class: 'dlg-cuerpo' }, el('p', { class: 'ayuda' }, 'Elige hasta 8 archivos. Solo se envía su texto, y los secretos nunca aparecen aquí.'), arbol),
    el('div', { class: 'dlg-pie' }, contador, boton('Cancelar', { clase: 'btn', onclick: () => dlg.close() }), listo));
  dlg.setAttribute('aria-labelledby', 'adj-titulo');
  dlg.showModal();
}
