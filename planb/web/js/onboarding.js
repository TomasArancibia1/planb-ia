// Primera vez, en tres pasos: agregar una clave, probar la salud, crear el primer proyecto.
import { cargarEstado, post, put } from './api.js';
import { S } from './estado.js';
import { olvidarSeleccionSoloLocal, puntoSalud } from './selector.js';
import { anunciar, bloqueError, boton, el, guardarLocal, reemplazar, segundos } from './util.js';
import { mostrarPantalla } from './pantallas.js';

export function onboardingPendiente() {
  const sinProveedor = !(S.estado?.proveedores || []).some((p) => p.configurado);
  const sinProyecto = S.proyectos.length === 0;
  return sinProveedor || sinProyecto;
}

export function marcarOnboardingHecho() {
  guardarLocal('onboarding', 'hecho');
}

export function mostrarOnboarding(alTerminar) {
  let paso = 0; // 0 clave, 1 salud, 2 proyecto
  let probado = false;
  let resultados = [];
  // Ollama cuenta como "configurado" sin clave: no debe dar por hecho el paso de la clave en una instalación nueva.
  let usaLocal = false;
  const ids = () => S.estado.proveedores.filter((p) => p.configurado && (usaLocal || !p.local)).map((p) => p.id);
  const tieneClave = () => usaLocal || S.estado.proveedores.some((p) => p.configurado && !p.local);
  const tieneProyecto = () => S.proyectos.length > 0;

  if (tieneClave()) paso = 1;
  if (tieneClave() && tieneProyecto()) paso = 1;

  const pintar = () => {
    if (paso === 1 && !tieneClave()) paso = 0;
    const filas = [
      { titulo: 'Agrega una clave', cuerpo: cuerpoClave },
      { titulo: 'Prueba que el modelo responde', cuerpo: cuerpoSalud },
      { titulo: 'Crea tu primer proyecto', cuerpo: cuerpoProyecto },
    ].map((f, k) => {
      const estado = k === paso ? 'actual' : k < paso ? 'hecho' : 'pendiente';
      return el('li', { class: 'onb-paso', datos: { estado }, 'aria-current': k === paso ? 'step' : undefined },
        el('span', { class: 'onb-num', 'aria-hidden': 'true' }, estado === 'hecho' ? '\u2713' : String(k + 1)),
        el('div', { class: 'onb-cuerpo' },
          el('h2', null, f.titulo, estado === 'hecho' ? el('span', { class: 'solo-lectores' }, ' (hecho)') : null),
          k === paso ? f.cuerpo() : null));
    });
    mostrarPantalla(
      el('h1', null, 'Bienvenido a Plan B'),
      el('p', { class: 'lead' }, 'Plan B te deja seguir trabajando con modelos gratuitos cuando se acaban tus tokens de Claude. Son tres pasos y toman unos minutos.'),
      el('ol', { class: 'onb-pasos' }, ...filas),
      el('div', { class: 'fila' },
        boton('Omitir por ahora', {
          clase: 'btn-plano',
          onclick: () => {
            marcarOnboardingHecho();
            alTerminar(null);
          },
        })),
      el('p', { class: 'ayuda' }, 'Si omites, Plan B abre con chats generales. Todo esto se puede hacer después desde Ajustes y la barra lateral.'));
    const h = document.querySelector('#pantalla .onb-paso[data-estado="actual"] input, #pantalla .onb-paso[data-estado="actual"] select, #pantalla .onb-paso[data-estado="actual"] button');
    h?.focus();
  };

  function cuerpoClave() {
    // Los proveedores que piden algo más que la clave (Cloudflare y su ID de cuenta) se configuran en Ajustes.
    const nubes = S.estado.proveedores.filter((p) => !p.local && (p.variables || []).length <= 1);
    const sel = el('select', { class: 'campo', id: 'onb-prov', 'aria-label': 'Proveedor' },
      ...nubes.map((p) => el('option', { value: p.id }, p.nombre + (p.configurado ? ' (ya tiene clave)' : ''))));
    const clave = el('input', { class: 'campo', id: 'onb-clave', type: 'password', autocomplete: 'off', spellcheck: 'false', placeholder: 'Pega aquí tu clave', 'aria-label': 'Clave del proveedor', 'aria-describedby': 'onb-nota' });
    const nota = el('p', { class: 'ayuda', id: 'onb-nota' });
    const actualizarNota = () => {
      const p = nubes.find((x) => x.id === sel.value);
      nota.textContent = (p && p.nota_datos) || 'La clave se guarda solo en tu PC y no vuelve a mostrarse.';
    };
    sel.addEventListener('change', actualizarNota);
    actualizarNota();
    const estado = el('div', { role: 'status' });
    const guardar = boton('Guardar clave y continuar', { clase: 'btn btn-primario', disabled: true });
    clave.addEventListener('input', () => {
      guardar.disabled = !clave.value.trim();
    });
    const hacer = async () => {
      if (!clave.value.trim()) return;
      guardar.disabled = true;
      try {
        await put(`/api/claves/${encodeURIComponent(sel.value)}`, { valor: clave.value.trim() });
        clave.value = '';
        S.estado = await cargarEstado();
        olvidarSeleccionSoloLocal();
        paso = 1;
        probado = false;
        anunciar('Clave guardada. Ahora prueba que el modelo responde.');
        pintar();
      } catch (e) {
        guardar.disabled = false;
        reemplazar(estado, bloqueError(e));
      }
    };
    guardar.addEventListener('click', hacer);
    clave.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        hacer();
      }
    });
    const local = S.estado.proveedores.find((p) => p.local);
    return el('div', { class: 'onb-cuerpo' },
      el('p', null, 'Elige un proveedor gratuito y pega su clave. Plan B la guarda en tu PC y no la muestra de nuevo.'),
      el('div', null, el('label', { class: 'etiqueta-campo', for: 'onb-prov' }, 'Proveedor'), sel),
      el('div', null, el('label', { class: 'etiqueta-campo', for: 'onb-clave' }, 'Clave'), clave),
      nota,
      el('div', { class: 'fila' }, guardar,
        local ? boton(`Usaré ${local.nombre} en mi PC`, {
          clase: 'btn',
          onclick: () => {
            usaLocal = true;
            paso = 1;
            pintar();
          },
        }) : null),
      estado);
  }

  function cuerpoSalud() {
    const salida = el('div', { role: 'status', 'aria-live': 'polite' });
    const botones = el('div', { class: 'fila' });
    const pintarResultados = () => {
      reemplazar(salida, ...resultados.map((r) => {
        const p = S.estado.proveedores.find((x) => x.id === r.provider);
        return el('div', { class: 'resultado-prueba' }, p ? puntoSalud({ ...p, salud: { fallos_seguidos: r.ok ? 0 : 3 } }) : null,
          el('span', null, `${p ? p.nombre : r.provider}: ${r.ok ? `respondió en ${segundos(r.segundos)}` : `no respondió. ${r.detalle || ''}`}`));
      }));
    };
    const probar = boton(resultados.length ? 'Probar de nuevo' : 'Probar ahora', { clase: 'btn btn-primario', icon: 'recargar' });
    probar.addEventListener('click', async () => {
      probar.disabled = true;
      reemplazar(salida, 'Probando con una petición mínima…');
      try {
        resultados = await post('/api/salud', { proveedores: ids() });
        for (const x of resultados) S.pruebas[x.provider] = { ok: x.ok, segundos: x.segundos, detalle: x.detalle, ts: Date.now() };
        probado = resultados.some((r) => r.ok);
        pintarResultados();
        anunciar(probado ? 'Al menos un proveedor respondió.' : 'Ningún proveedor respondió.');
        if (probado) {
          paso = 2;
          setTimeout(pintar, 900);
        } else {
          salida.appendChild(bloqueError({
            que: 'Ningún proveedor respondió',
            por_que: 'La clave puede estar mal copiada, vencida, o el servicio está caído en este momento.',
            como: 'Revisa la clave en Ajustes, pégala de nuevo sin espacios, y vuelve a probar. Puedes continuar y corregirlo después.',
          }));
        }
      } catch (e) {
        reemplazar(salida, bloqueError(e));
      } finally {
        probar.disabled = false;
      }
    });
    botones.append(probar, boton('Continuar sin probar', {
      clase: 'btn',
      onclick: () => {
        paso = 2;
        pintar();
      },
    }));
    if (resultados.length) pintarResultados();
    return el('div', { class: 'onb-cuerpo' },
      el('p', null, 'Plan B manda una pregunta mínima a cada proveedor con clave y mide cuánto tarda. Gasta una fracción de tu cuota gratuita.'),
      botones, salida);
  }

  function cuerpoProyecto() {
    const nombre = el('input', { class: 'campo', id: 'onb-nombre', type: 'text', placeholder: 'Ejemplo: Tienda web', maxlength: '80', 'aria-label': 'Nombre del proyecto' });
    const carpeta = el('input', { class: 'campo', id: 'onb-carpeta', type: 'text', placeholder: 'Ejemplo: C:\\Users\\tu-nombre\\proyectos\\tienda', spellcheck: 'false', 'aria-label': 'Carpeta del proyecto', 'aria-describedby': 'onb-carpeta-ayuda' });
    const estado = el('div', { role: 'status' });
    const crear = boton('Crear proyecto y empezar', { clase: 'btn btn-primario', disabled: true });
    nombre.addEventListener('input', () => {
      crear.disabled = !nombre.value.trim();
    });
    const hacer = async () => {
      if (!nombre.value.trim()) return;
      crear.disabled = true;
      try {
        const cuerpo = { nombre: nombre.value.trim() };
        if (carpeta.value.trim()) cuerpo.carpeta = carpeta.value.trim();
        const p = await post('/api/proyectos', cuerpo);
        marcarOnboardingHecho();
        alTerminar(p);
      } catch (e) {
        crear.disabled = false;
        reemplazar(estado, bloqueError(e));
      }
    };
    crear.addEventListener('click', hacer);
    nombre.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        hacer();
      }
    });
    return el('div', { class: 'onb-cuerpo' },
      el('p', null, 'Un proyecto es una carpeta de tu disco. Plan B la lee donde está y no copia nada.'),
      el('div', null, el('label', { class: 'etiqueta-campo', for: 'onb-nombre' }, 'Nombre'), nombre),
      el('div', null, el('label', { class: 'etiqueta-campo', for: 'onb-carpeta' }, 'Carpeta (opcional)'), carpeta,
        el('p', { class: 'ayuda', id: 'onb-carpeta-ayuda' }, 'Pega la ruta de una carpeta que ya existe. Si la dejas vacía, Plan B crea una carpeta nueva con el nombre del proyecto.')),
      el('div', { class: 'fila' }, crear), estado);
  }

  pintar();
}
