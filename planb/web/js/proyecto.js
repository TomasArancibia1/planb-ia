// Panel de proyecto: instrucciones, árbol de archivos, reindexar y privacidad.
import { borrar, get, post, put } from './api.js';
import { crearArbol } from './arbol.js';
import { confirmar } from './confirmar.js';
import { S, emitir, nav } from './estado.js';
import {
  anunciar, bloqueError, boton, bytes, el, estadoVacio, icono, interruptor, numero, reemplazar, segundos, toast, vaciar,
} from './util.js';

export async function renderProyecto(id, archivoInicial) {
  const raiz = document.getElementById('vista');
  vaciar(raiz);
  raiz.appendChild(el('div', { class: 'pagina' }, el('div', { class: 'pagina-interior' }, el('p', { class: 'ayuda', role: 'status' }, 'Cargando el proyecto…'))));
  let p;
  try {
    p = id === 'general'
      ? { id: 'general', nombre: 'General', raiz: '', sensible: false, instrucciones: '', general: true }
      : await get(`/api/proyectos/${encodeURIComponent(id)}`);
  } catch (e) {
    reemplazar(raiz, el('div', { class: 'pagina' }, el('div', { class: 'pagina-interior' },
      bloqueError(e, { reintentar: () => renderProyecto(id) }),
      boton('Volver a los chats', { clase: 'btn', onclick: () => nav.nuevoChat('general') }))));
    return;
  }
  if (S.proyectoId !== id || S.vista !== 'proyecto') return;
  pintar(raiz, p, archivoInicial);
}

function pintar(raiz, p, archivoInicial) {
  const menu = boton(null, { clase: 'btn-icono solo-estrecho', icon: 'menu', etiqueta: 'Abrir la barra lateral', onclick: () => nav.abrirLateral() });
  const nombre = p.nombre;

  // Instrucciones
  const areaInstr = el('textarea', { class: 'campo', id: 'instrucciones', rows: '9', spellcheck: 'true', placeholder: 'Ejemplo: Responde en español neutro. El proyecto usa Python 3.12 y pytest. No cambies nada en la carpeta datos/.' });
  areaInstr.value = p.instrucciones || '';
  const guardar = boton('Guardar instrucciones', { clase: 'btn btn-primario', disabled: true });
  const estadoInstr = el('span', { class: 'ayuda', role: 'status' });
  areaInstr.addEventListener('input', () => {
    guardar.disabled = areaInstr.value === (p.instrucciones || '');
    estadoInstr.textContent = guardar.disabled ? '' : 'Cambios sin guardar';
  });
  guardar.addEventListener('click', async () => {
    guardar.disabled = true;
    try {
      const r = await put(`/api/proyectos/${encodeURIComponent(p.id)}`, { instrucciones: areaInstr.value });
      p.instrucciones = r?.instrucciones ?? areaInstr.value;
      estadoInstr.textContent = 'Instrucciones guardadas. Los chats nuevos y los siguientes mensajes ya las usan.';
      anunciar('Instrucciones guardadas.');
    } catch (e) {
      guardar.disabled = false;
      estadoInstr.textContent = '';
      toast(`${e.que}. ${e.como || ''}`, 'error', 7000);
    }
  });

  // Árbol y vista de archivo
  const vista = el('div', { class: 'vista-archivo', 'aria-live': 'polite' });
  const abrirArchivo = async (ruta) => {
    reemplazar(vista, el('p', { class: 'ayuda' }, 'Cargando archivo…'));
    try {
      const a = await get(`/api/proyectos/${encodeURIComponent(p.id)}/archivo?ruta=${encodeURIComponent(ruta)}`);
      reemplazar(vista, el('p', { class: 'ruta-mono' }, a.ruta || ruta),
        a.binario
          ? el('p', { class: 'ayuda' }, 'Es un archivo binario: Plan B no lo lee ni lo indexa.')
          : el('pre', { tabindex: '0', 'aria-label': `Contenido de ${ruta}` }, a.contenido || ''),
        a.truncado ? el('p', { class: 'ayuda' }, 'Se muestra solo el comienzo del archivo porque es largo.') : null);
    } catch (e) {
      reemplazar(vista, bloqueError(e));
    }
  };
  const arbol = crearArbol({
    proyectoId: p.id,
    alElegirArchivo: (ruta, b) => {
      raiz.querySelectorAll('.arbol-nodo[aria-selected="true"]').forEach((x) => x.setAttribute('aria-selected', 'false'));
      b.setAttribute('aria-selected', 'true');
      abrirArchivo(ruta);
    },
  });
  if (archivoInicial) queueMicrotask(() => abrirArchivo(archivoInicial));

  // Reindexar
  const resultadoIdx = el('p', { class: 'ayuda', role: 'status' });
  const btnIdx = boton('Reindexar', { clase: 'btn', icon: 'recargar' });
  btnIdx.addEventListener('click', async () => {
    btnIdx.disabled = true;
    resultadoIdx.textContent = 'Reindexando…';
    try {
      const r = await post(`/api/proyectos/${encodeURIComponent(p.id)}/reindexar`);
      resultadoIdx.textContent = `Listo en ${segundos(r.segundos)}: ${numero(r.archivos)} archivos revisados, ${numero(r.actualizados)} actualizados, ${numero(r.borrados)} borrados del índice.`;
      anunciar(resultadoIdx.textContent);
    } catch (e) {
      reemplazar(resultadoIdx, bloqueError(e));
    } finally {
      btnIdx.disabled = false;
    }
  });

  // Sensible
  const sens = interruptor({
    id: 'sensible',
    etiqueta: 'Sensible: solo local',
    activo: !!p.sensible,
    onchange: async (valor) => {
      try {
        await put(`/api/proyectos/${encodeURIComponent(p.id)}`, { sensible: valor });
        p.sensible = valor;
        const pr = S.proyectos.find((x) => x.id === p.id);
        if (pr) pr.sensible = valor;
        emitir('proyectos-cambiaron');
        toast(valor ? 'Proyecto sensible: solo responden modelos locales.' : 'Proyecto normal: pueden responder modelos en la nube.', 'ok');
      } catch (e) {
        sens.setAttribute('aria-checked', valor ? 'false' : 'true');
        toast(`${e.que}. ${e.como || ''}`, 'error', 7000);
      }
    },
  });

  // Nombre
  const campoNombre = el('input', { class: 'campo', id: 'nombre-proyecto', type: 'text', value: nombre, maxlength: '80' });
  const btnNombre = boton('Cambiar nombre', { clase: 'btn', disabled: true });
  campoNombre.addEventListener('input', () => {
    btnNombre.disabled = !campoNombre.value.trim() || campoNombre.value.trim() === p.nombre;
  });
  btnNombre.addEventListener('click', async () => {
    try {
      const r = await put(`/api/proyectos/${encodeURIComponent(p.id)}`, { nombre: campoNombre.value.trim() });
      p.nombre = r?.nombre || campoNombre.value.trim();
      const pr = S.proyectos.find((x) => x.id === p.id);
      if (pr) pr.nombre = p.nombre;
      emitir('proyectos-cambiaron');
      document.getElementById('titulo-proyecto').textContent = p.nombre;
      btnNombre.disabled = true;
      toast('Nombre cambiado.', 'ok');
    } catch (e) {
      toast(`${e.que}. ${e.como || ''}`, 'error', 7000);
    }
  });

  const olvidar = boton('Quitar de Plan B', { clase: 'btn btn-peligro' });
  olvidar.addEventListener('click', async () => {
    const ok = await confirmar({
      titulo: `¿Quitar "${p.nombre}" de Plan B?`,
      texto: 'Plan B deja de mostrar este proyecto. Tu carpeta, tus archivos y la carpeta .planb con los chats no se borran.',
      ok: 'Quitar proyecto',
      cancelar: 'Conservar',
      peligro: true,
    });
    if (!ok) return;
    try {
      await borrar(`/api/proyectos/${encodeURIComponent(p.id)}`);
      S.proyectos = S.proyectos.filter((x) => x.id !== p.id);
      emitir('proyectos-cambiaron');
      toast('Proyecto quitado. Tu carpeta sigue intacta.', 'ok');
      nav.nuevoChat('general');
    } catch (e) {
      toast(`${e.que}. ${e.como || ''}`, 'error', 7000);
    }
  });

  const nuevo = boton('Chat nuevo en este proyecto', { clase: 'btn btn-primario', icon: 'plus', onclick: () => nav.nuevoChat(p.id) });

  if (p.general) {
    reemplazar(raiz, el('div', { class: 'pagina' }, el('div', { class: 'pagina-interior' },
      estadoVacio({
        titulo: 'General es el espacio de los chats sin proyecto',
        porque: 'No apunta a ninguna carpeta de tu disco, por eso no tiene archivos, instrucciones ni índice.',
        como: 'Crea un proyecto desde la barra lateral cuando quieras que Plan B lea una carpeta.',
        accion: nuevo,
      }))));
    return;
  }

  reemplazar(raiz,
    el('div', { class: 'pagina-cab' }, menu),
    el('div', { class: 'pagina' }, el('div', { class: 'pagina-interior' },
      el('header', { class: 'sec' },
        el('h1', { class: 'pagina-titulo', id: 'titulo-proyecto' }, p.nombre),
        el('p', { class: 'ruta-mono' }, icono('carpeta', 15), ' ', p.raiz || p.ruta || ''),
        el('div', { class: 'fila' }, nuevo)),

      el('section', { class: 'sec', 'aria-labelledby': 'h-instr' },
        el('div', { class: 'sec-cab' }, el('h2', { id: 'h-instr' }, 'Instrucciones del proyecto'),
          el('p', null, 'Plan B las lee antes de cada conversación de este proyecto. Se guardan en .planb/INSTRUCCIONES.md y también puedes editarlas a mano.')),
        el('label', { for: 'instrucciones', class: 'solo-lectores' }, 'Instrucciones del proyecto'),
        areaInstr, el('div', { class: 'fila' }, guardar, estadoInstr)),

      el('section', { class: 'sec', 'aria-labelledby': 'h-arch' },
        el('div', { class: 'sec-cab' }, el('h2', { id: 'h-arch' }, 'Archivos'),
          el('p', null, 'Plan B lee tu carpeta donde está, sin copiarla. Las carpetas se cargan al abrirlas.')),
        el('div', { class: 'proy-layout' }, el('div', null, arbol), vista),
        el('div', { class: 'fila' }, btnIdx),
        resultadoIdx,
        el('p', { class: 'ayuda' }, 'El índice permite buscar en archivos y chats con Ctrl+K. Se puede borrar y reconstruir sin perder nada.')),

      el('section', { class: 'sec', 'aria-labelledby': 'h-priv' },
        el('div', { class: 'sec-cab' }, el('h2', { id: 'h-priv' }, 'Privacidad')),
        el('div', { class: 'fila-ctl' },
          el('div', null, el('label', { for: 'sensible', class: 'etiqueta-campo' }, 'Sensible: solo local'),
            el('p', { class: 'ayuda' }, 'Si lo activas, este proyecto solo habla con modelos locales (Ollama). Nada de su contenido sale de tu PC. Los conectores externos (correo, calendario, Drive, servidores MCP) también quedan desactivados en él; solo funciona la oficina local.')),
          sens)),

      el('section', { class: 'sec', 'aria-labelledby': 'h-nom' },
        el('div', { class: 'sec-cab' }, el('h2', { id: 'h-nom' }, 'Nombre y registro')),
        el('div', null, el('label', { for: 'nombre-proyecto', class: 'etiqueta-campo' }, 'Nombre del proyecto'), campoNombre),
        el('div', { class: 'fila' }, btnNombre),
        el('p', { class: 'ayuda' }, 'Quitar el proyecto solo borra su registro en Plan B. Tu carpeta nunca se borra.'),
        el('div', { class: 'fila' }, olvidar)))));
  void bytes;
}
