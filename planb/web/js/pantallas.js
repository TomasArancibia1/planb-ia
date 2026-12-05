// Pantallas completas: sin conexión con el servidor, sesión caída y cargando.
import { api, cargarEstado } from './api.js';
import { boton, el, icono, reemplazar } from './util.js';

const pantalla = () => document.getElementById('pantalla');
const app = () => document.getElementById('app');

export function mostrarPantalla(...nodos) {
  reemplazar(pantalla(), el('div', { class: 'pantalla-interior' }, ...nodos));
  pantalla().hidden = false;
  app().hidden = true;
  document.getElementById('carga').hidden = true;
  const h1 = pantalla().querySelector('h1');
  if (h1) {
    h1.setAttribute('tabindex', '-1');
    h1.focus();
  }
}

export function ocultarPantalla() {
  pantalla().hidden = true;
  app().hidden = false;
  document.getElementById('carga').hidden = true;
}

export function pantallaSinConexion(alReintentar) {
  const estado = el('p', { class: 'ayuda', role: 'status' });
  mostrarPantalla(
    el('h1', null, 'Plan B no responde'),
    el('p', { class: 'lead' }, 'La página abrió, pero el servidor local no contesta. Sin él no hay chats, archivos ni modelos.'),
    el('p', null, 'Esto pasa cuando cerraste la ventana del servidor, reiniciaste el PC o el servidor falló al arrancar.'),
    el('ol', { class: 'pasos-lista' },
      el('li', null, el('div', null, 'Abre Plan B desde su acceso directo (escritorio o barra de tareas). Eso inicia el servidor y abre esta página.')),
      el('li', null, el('div', null, 'Si no tienes el acceso directo, ejecuta ', el('code', null, 'scripts\\iniciar.bat'), ' dentro de la carpeta de Plan B.')),
      el('li', null, el('div', null, 'Si nada de eso abre, ejecuta ', el('code', null, 'python -m planb abrir'), ' en una terminal dentro de esa carpeta.')),
      el('li', null, el('div', null, 'Cuando el servidor esté arriba, pulsa Reintentar.'))),
    el('div', { class: 'fila' },
      boton('Reintentar', {
        clase: 'btn btn-primario',
        icon: 'recargar',
        onclick: async () => {
          estado.textContent = 'Probando la conexión…';
          try {
            await cargarEstado();
            alReintentar();
          } catch {
            estado.textContent = 'Todavía no responde. Revisa que el servidor esté corriendo e inténtalo otra vez.';
          }
        },
      })),
    estado);
}

export function pantallaSesionCaida() {
  mostrarPantalla(
    el('h1', null, 'Tu sesión se cerró'),
    el('p', { class: 'lead' }, 'Plan B no reconoce este navegador y por eso rechazó la petición.'),
    el('p', null, 'La sesión vive en una cookie que se borra al limpiar los datos del navegador o al cambiar el token de instalación.'),
    el('ol', { class: 'pasos-lista' },
      el('li', null, el('div', null, 'Cierra esta ventana.')),
      el('li', null, el('div', null, 'Abre Plan B de nuevo desde su acceso directo. Ese acceso lleva el enlace con tu token y vuelve a crear la sesión.')),
      el('li', null, el('div', null, 'Si no hay acceso directo, ejecuta ', el('code', null, 'python -m planb abrir'), ' en la carpeta de Plan B.'))),
    el('div', { class: 'fila' },
      boton('Ya lo abrí, reintentar', { clase: 'btn btn-primario', icon: 'recargar', onclick: () => location.reload() })),
    el('p', { class: 'ayuda' }, icono('candado', 14), ' Tus chats y archivos no se borraron: siguen en tu disco.'));
}

export async function sondear() {
  try {
    await api('GET', '/api/estado');
    return true;
  } catch {
    return false;
  }
}
