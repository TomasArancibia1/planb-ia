// Confirmación dentro de la página (no usa confirm() del navegador).
import { boton, el, reemplazar } from './util.js';

export function confirmar({ titulo, texto, ok = 'Aceptar', cancelar = 'Cancelar', peligro = false }) {
  const dlg = document.getElementById('dlg-confirmar');
  return new Promise((resolver) => {
    let respuesta = false;
    const cerrar = (v) => {
      respuesta = v;
      dlg.close();
    };
    const botonCancelar = boton(cancelar, { clase: 'btn', onclick: () => cerrar(false) });
    const botonOk = boton(ok, { clase: peligro ? 'btn btn-peligro' : 'btn btn-primario', onclick: () => cerrar(true) });
    reemplazar(dlg,
      el('div', { class: 'dlg-cab' }, el('h2', { id: 'confirmar-titulo' }, titulo)),
      el('div', { class: 'dlg-cuerpo' }, el('p', null, texto)),
      el('div', { class: 'dlg-pie' }, botonCancelar, botonOk));
    dlg.setAttribute('aria-labelledby', 'confirmar-titulo');
    dlg.addEventListener('close', () => resolver(respuesta), { once: true });
    dlg.showModal();
    botonCancelar.focus();
  });
}
