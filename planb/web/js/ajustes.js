// Ajustes: claves (solo escritura), prioridad, salto automático, tema, salud y auditoría.
import { borrar, get, post, put } from './api.js';
import { confirmar } from './confirmar.js';
import { S, emitir, nav, refrescarEstado, saludDe } from './estado.js';
import { seccionAgregarIA } from './propios.js';
import { olvidarSeleccionSoloLocal, puntoSalud } from './selector.js';
import {
  anunciar, bloqueError, boton, el, hora, icono, interruptor, numero, reemplazar, segundos, toast, vaciar,
} from './util.js';

let instalador = null; // evento beforeinstallprompt guardado

export function guardarInstalador(e) {
  instalador = e;
}

async function guardarConfig(parcial, aviso) {
  const anterior = S.config;
  S.config = { ...S.config, ...parcial };
  try {
    const r = await put('/api/config', S.config);
    if (r && typeof r === 'object' && r.prioridad) S.config = { ...S.config, ...r };
    if (aviso) toast(aviso, 'ok', 2500);
    emitir('config-cambio');
    return true;
  } catch (e) {
    S.config = anterior;
    toast(`${e.que}. ${e.como || ''}`, 'error', 7000);
    return false;
  }
}

// ---------- claves ----------

// Variables que no son la clave (el ID de cuenta de Cloudflare). No es un secreto, pero va por la misma ruta de solo escritura.
function campoExtra(p, variable, alCambiar) {
  const campo = el('input', {
    class: 'campo',
    type: 'text',
    id: `extra-${p.id}-${variable}`,
    autocomplete: 'off',
    spellcheck: 'false',
    placeholder: (p.faltan || []).includes(variable) ? 'Pega aquí el ID de cuenta' : 'ID de cuenta guardado; pega otro para cambiarlo',
    'aria-label': `ID de cuenta de ${p.nombre}`,
  });
  const guardar = boton('Guardar ID de cuenta', { clase: 'btn btn-suave', disabled: true });
  campo.addEventListener('input', () => {
    guardar.disabled = !campo.value.trim();
  });
  guardar.addEventListener('click', async () => {
    guardar.disabled = true;
    try {
      await put(`/api/claves/${encodeURIComponent(p.id)}`, { valor: campo.value.trim(), variable });
      campo.value = '';
      toast(`ID de cuenta de ${p.nombre} guardado.`, 'ok');
      await refrescarEstado();
      alCambiar();
    } catch (e) {
      guardar.disabled = false;
      toast(`${e.que}. ${e.como || ''}`, 'error', 7000);
    }
  });
  return el('div', { class: 'fila' }, campo, guardar);
}

function seccionClaves(alCambiar) {
  const lista = el('ul', { class: 'lista-filas' });
  for (const p of S.estado.proveedores) {
    const campo = el('input', {
      class: 'campo',
      type: 'password',
      id: `clave-${p.id}`,
      autocomplete: 'off',
      spellcheck: 'false',
      placeholder: p.configurado ? 'Clave nueva para reemplazarla' : 'Pega aquí tu clave',
      'aria-label': `Clave de ${p.nombre}`,
      'aria-describedby': `nota-${p.id}`,
    });
    const guardar = boton('Guardar clave', { clase: 'btn btn-suave', disabled: true });
    campo.addEventListener('input', () => {
      guardar.disabled = !campo.value.trim();
    });
    const estado = el('span', { class: 'ayuda', role: 'status' });
    const hacer = async () => {
      const valor = campo.value.trim();
      if (!valor) return;
      guardar.disabled = true;
      try {
        await put(`/api/claves/${encodeURIComponent(p.id)}`, { valor });
        campo.value = '';
        toast(`Clave de ${p.nombre} guardada. No se vuelve a mostrar.`, 'ok');
        anunciar(`Clave de ${p.nombre} guardada.`);
        olvidarSeleccionSoloLocal();
        await refrescarEstado();
        alCambiar();
      } catch (e) {
        guardar.disabled = false;
        reemplazar(estado, `${e.que}. ${e.como || ''}`);
      }
    };
    guardar.addEventListener('click', hacer);
    campo.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        hacer();
      }
    });
    const acciones = [];
    const usaClave = (p.variables || []).length > 0;
    if (usaClave) {
      acciones.push(campo, guardar);
      for (const v of (p.variables || []).slice(1)) acciones.push(campoExtra(p, v, alCambiar));
      if (p.configurado) {
        acciones.push(boton('Borrar clave', {
          clase: 'btn btn-peligro',
          onclick: async () => {
            const ok = await confirmar({
              titulo: `¿Borrar la clave de ${p.nombre}?`,
              texto: 'Plan B dejará de usar este proveedor hasta que pegues otra clave.',
              ok: 'Borrar clave',
              cancelar: 'Conservar',
              peligro: true,
            });
            if (!ok) return;
            try {
              await borrar(`/api/claves/${encodeURIComponent(p.id)}`);
              toast(`Clave de ${p.nombre} borrada.`, 'ok');
              await refrescarEstado();
              alCambiar();
            } catch (e) {
              toast(`${e.que}. ${e.como || ''}`, 'error', 7000);
            }
          },
        }));
      }
    } else if (p.propio) {
      acciones.push(el('p', { class: 'ayuda' }, 'Esta IA propia no usa clave. Para cambiarla o quitarla usa la lista de IAs propias de arriba.'));
    } else {
      acciones.push(el('p', { class: 'ayuda' }, 'Corre en tu PC y no usa clave. Si Ollama no está corriendo, Plan B no podrá usarlo.'));
    }
    lista.appendChild(el('li', { class: 'fila-prov' },
      el('div', { class: 'fila-prov-nombre' },
        el('strong', null, puntoSalud(p), p.nombre),
        el('span', { class: p.configurado ? 'pill pill-ok' : 'pill' }, p.local ? 'Local' : p.configurado ? (usaClave ? 'Clave configurada' : 'Sin clave necesaria') : 'Sin clave')),
      el('div', { class: 'fila-prov-clave' }, ...acciones, estado),
      el('p', { class: 'fila-prov-nota', id: `nota-${p.id}` }, p.nota_datos || 'Sin nota de privacidad registrada para este proveedor.')));
  }
  return el('section', { class: 'sec', 'aria-labelledby': 'h-claves', id: 'sec-claves' },
    el('div', { class: 'sec-cab' }, el('h2', { id: 'h-claves' }, 'Claves de los proveedores'),
      el('p', null, 'Las claves solo se escriben aquí. Plan B las guarda en tu PC y nunca las vuelve a mostrar ni las envía al navegador.')),
    seccionAgregarIA(alCambiar),
    lista);
}

// ---------- conectores ----------

function seccionConectores() {
  return el('section', { class: 'sec', 'aria-labelledby': 'h-conectores', id: 'sec-conectores' },
    el('div', { class: 'sec-cab' }, el('h2', { id: 'h-conectores' }, 'Conectores'),
      el('p', null, 'Correo, calendario, Drive, hojas, archivos de Excel, Word y PDF, y servidores MCP. Los conectas, eliges si el modelo puede leer sin preguntar y apruebas cada vez que quiera escribir o enviar algo.')),
    el('div', { class: 'fila' }, boton('Abrir Conectores', { clase: 'btn btn-primario', icon: 'enchufe', id: 'ajustes-ir-conectores', onclick: () => nav.abrirConectores() })));
}

// ---------- prioridad ----------

function seccionPrioridad() {
  const nombres = Object.fromEntries(S.estado.proveedores.map((p) => [p.id, p]));
  const orden = [...new Set([...(S.config.prioridad || []), ...S.estado.proveedores.map((p) => p.id)])].filter((id) => nombres[id]);
  const ol = el('ol', { class: 'lista-filas', 'aria-label': 'Orden de prioridad' });
  let arrastrado = null;

  const aplicar = async (nuevo, idFoco, dir) => {
    const ok = await guardarConfig({ prioridad: nuevo });
    if (!ok) return;
    pintar(nuevo);
    if (!idFoco) return;
    const fila = ol.querySelector(`[data-id="${idFoco}"]`);
    const destino = fila?.querySelector(`[data-dir="${dir}"]:not(:disabled)`) || fila?.querySelector('[data-dir]:not(:disabled)');
    destino?.focus();
  };

  const pintar = (lista) => {
    vaciar(ol);
    lista.forEach((id, k) => {
      const p = nombres[id];
      const li = el('li', { class: 'prio', draggable: 'true', datos: { id } });
      const subir = boton(null, { clase: 'btn-icono', icon: 'subir', etiqueta: `Subir ${p.nombre} en la prioridad`, disabled: k === 0, datos: { dir: 'subir' } });
      const bajar = boton(null, { clase: 'btn-icono', icon: 'bajar', etiqueta: `Bajar ${p.nombre} en la prioridad`, disabled: k === lista.length - 1, datos: { dir: 'bajar' } });
      const mover = (delta) => {
        const nuevo = [...lista];
        const [x] = nuevo.splice(k, 1);
        nuevo.splice(k + delta, 0, x);
        anunciar(`${p.nombre} ahora está en la posición ${k + delta + 1} de ${nuevo.length}.`);
        aplicar(nuevo, id, delta < 0 ? 'subir' : 'bajar');
      };
      subir.addEventListener('click', () => mover(-1));
      bajar.addEventListener('click', () => mover(1));
      li.append(
        el('span', { class: 'prio-asa', 'aria-hidden': 'true', title: 'Arrastra para reordenar' }, icono('asa', 18)),
        el('span', { class: 'prio-orden' }, `${k + 1}.`),
        el('span', { class: 'prio-nombre' }, puntoSalud(p), p.nombre, el('small', null, p.configurado ? p.modelo : 'sin clave')),
        el('span', { class: 'prio-mov' }, subir, bajar));
      li.addEventListener('dragstart', (e) => {
        arrastrado = id;
        li.dataset.arrastrando = 'true';
        e.dataTransfer.effectAllowed = 'move';
        e.dataTransfer.setData('text/plain', id);
      });
      li.addEventListener('dragend', () => {
        arrastrado = null;
        li.dataset.arrastrando = 'false';
        ol.querySelectorAll('[data-sobre="true"]').forEach((x) => { x.dataset.sobre = 'false'; });
      });
      li.addEventListener('dragover', (e) => {
        if (!arrastrado || arrastrado === id) return;
        e.preventDefault();
        li.dataset.sobre = 'true';
      });
      li.addEventListener('dragleave', () => {
        li.dataset.sobre = 'false';
      });
      li.addEventListener('drop', (e) => {
        e.preventDefault();
        li.dataset.sobre = 'false';
        const origen = arrastrado || e.dataTransfer.getData('text/plain');
        if (!origen || origen === id) return;
        const antes = lista.indexOf(origen) < lista.indexOf(id);
        const nuevo = lista.filter((x) => x !== origen);
        nuevo.splice(nuevo.indexOf(id) + (antes ? 1 : 0), 0, origen);
        anunciar(`${nombres[origen].nombre} ahora está en la posición ${nuevo.indexOf(origen) + 1} de ${nuevo.length}.`);
        aplicar(nuevo);
      });
      ol.appendChild(li);
    });
  };
  pintar(orden);

  const interSalto = interruptor({
    id: 'salto-auto',
    etiqueta: 'Salto automático',
    activo: !!S.config.salto_automatico,
    onchange: async (valor) => {
      const ok = await guardarConfig({ salto_automatico: valor }, valor ? 'Salto automático activado.' : 'Salto automático apagado.');
      if (!ok) interSalto.setAttribute('aria-checked', valor ? 'false' : 'true');
      else S.salto = valor;
    },
  });

  return el('section', { class: 'sec', 'aria-labelledby': 'h-prio', id: 'sec-prioridad' },
    el('div', { class: 'sec-cab' }, el('h2', { id: 'h-prio' }, 'Prioridad y salto automático'),
      el('p', null, 'Plan B prueba los proveedores de arriba hacia abajo. Los que fallaron varias veces seguidas bajan solos un rato. Arrastra una fila o usa las flechas.')),
    ol,
    el('div', { class: 'fila-ctl' },
      el('div', null, el('label', { for: 'salto-auto', class: 'etiqueta-campo' }, 'Salto automático'),
        el('p', { class: 'ayuda' }, 'Si un modelo falla antes de responder, Plan B sigue con el siguiente de la lista y te avisa en el chat.')),
      interSalto));
}

// ---------- apariencia y comandos ----------

function seccionPreferencias() {
  const temas = [['auto', 'Automático'], ['claro', 'Claro'], ['oscuro', 'Oscuro']];
  const grupo = el('div', { class: 'segmentos', role: 'radiogroup', 'aria-label': 'Tema' });
  const marcar = (id) => grupo.querySelectorAll('button').forEach((b) => b.setAttribute('aria-checked', b.dataset.tema === id ? 'true' : 'false'));
  for (const [id, texto] of temas) {
    const b = el('button', { type: 'button', role: 'radio', datos: { tema: id }, 'aria-checked': (S.config.tema || 'auto') === id ? 'true' : 'false' }, texto);
    b.addEventListener('click', async () => {
      window.PlanBTema?.aplicar(id);
      marcar(id);
      await guardarConfig({ tema: id });
    });
    grupo.appendChild(b);
  }
  const tiempo = el('input', { class: 'campo campo-estrecho', id: 'cmd-timeout', type: 'number', min: '5', max: '300', step: '5', value: String(S.config.comando_timeout_s ?? 60) });
  tiempo.addEventListener('change', async () => {
    let n = Math.round(Number(tiempo.value));
    if (!Number.isFinite(n)) n = 60;
    n = Math.min(300, Math.max(5, n));
    tiempo.value = String(n);
    await guardarConfig({ comando_timeout_s: n }, `Los comandos se cortan a los ${n} s.`);
  });
  return el('section', { class: 'sec', 'aria-labelledby': 'h-pref', id: 'sec-pref' },
    el('div', { class: 'sec-cab' }, el('h2', { id: 'h-pref' }, 'Tema y comandos')),
    el('div', null, el('span', { class: 'etiqueta-campo', id: 'lbl-tema' }, 'Tema'), grupo),
    el('div', null,
      el('label', { for: 'cmd-timeout', class: 'etiqueta-campo' }, 'Tiempo máximo de un comando (segundos)'),
      tiempo,
      el('p', { class: 'ayuda' }, 'Aplica a los comandos que apruebes en modo Agente. Entre 5 y 300 segundos.')));
}

// ---------- salud ----------

function seccionSalud() {
  const cuerpo = el('tbody');
  const estado = el('p', { class: 'ayuda', role: 'status' });
  const pintar = () => {
    vaciar(cuerpo);
    for (const p of S.estado.proveedores) {
      const s = saludDe(p);
      const sa = p.salud || {};
      const prueba = S.pruebas[p.id];
      cuerpo.appendChild(el('tr', null,
        el('td', null, el('span', { class: 'prio-nombre' }, puntoSalud(p), p.nombre)),
        el('td', null, s.texto),
        el('td', { class: 'num' }, p.configurado ? numero(sa.ok_recientes ?? 0) : '—'),
        el('td', { class: 'num' }, p.configurado ? numero(sa.fallos_seguidos ?? 0) : '—'),
        el('td', { class: 'num' }, sa.latencia_mediana_s != null ? segundos(sa.latencia_mediana_s) : '—'),
        el('td', null, prueba ? (prueba.ok ? `Respondió en ${segundos(prueba.segundos)}` : `Falló: ${prueba.detalle || 'sin detalle'}`) : 'Sin probar')));
    }
  };
  pintar();
  const probar = boton('Probar todos los configurados', { clase: 'btn btn-suave', icon: 'recargar' });
  probar.addEventListener('click', async () => {
    const ids = S.estado.proveedores.filter((p) => p.configurado).map((p) => p.id);
    if (!ids.length) {
      estado.textContent = 'No hay proveedores con clave. Agrega una arriba para probarla.';
      return;
    }
    probar.disabled = true;
    estado.textContent = 'Probando con una petición mínima a cada proveedor…';
    try {
      const r = await post('/api/salud', { proveedores: ids });
      for (const x of r) S.pruebas[x.provider] = { ok: x.ok, segundos: x.segundos, detalle: x.detalle, ts: Date.now() };
      const buenos = r.filter((x) => x.ok).length;
      estado.textContent = `${buenos} de ${r.length} proveedores respondieron.`;
      anunciar(estado.textContent);
      pintar();
      emitir('estado-cambio');
    } catch (e) {
      reemplazar(estado, bloqueError(e));
    } finally {
      probar.disabled = false;
    }
  });
  return el('section', { class: 'sec', 'aria-labelledby': 'h-salud', id: 'sec-salud' },
    el('div', { class: 'sec-cab' }, el('h2', { id: 'h-salud' }, 'Salud de los proveedores'),
      el('p', null, 'Resumen de las últimas 20 llamadas de cada proveedor. Probar envía una petición mínima real y puede gastar una fracción de tu cuota gratuita.')),
    el('div', { class: 'scroll-x' }, el('table', { class: 'tabla-datos' },
      el('thead', null, el('tr', null,
        el('th', { scope: 'col' }, 'Proveedor'), el('th', { scope: 'col' }, 'Estado'),
        el('th', { scope: 'col', class: 'num' }, 'Éxitos'), el('th', { scope: 'col', class: 'num' }, 'Fallos seguidos'),
        el('th', { scope: 'col', class: 'num' }, 'Mediana'), el('th', { scope: 'col' }, 'Última prueba'))),
      cuerpo)),
    el('div', { class: 'fila' }, probar), estado);
}

// ---------- auditoría ----------

function filaAuditoria(l) {
  if (typeof l === 'string') {
    try {
      l = JSON.parse(l);
    } catch {
      return el('tr', null, el('td', { colspan: '3', class: 'mono' }, l));
    }
  }
  const { ts, evento, tipo, accion, herramienta, estado, ...resto } = l;
  const cuando = ts ? `${hora(ts)}` : '';
  const que = [evento || tipo || accion, herramienta].filter(Boolean).join(' · ');
  const detalle = Object.entries(resto).map(([k, val]) => `${k}: ${typeof val === 'string' ? val : JSON.stringify(val)}`).join(' · ');
  return el('tr', null,
    el('td', { class: 'mono' }, ts ? `${new Date(ts).toLocaleDateString('es-CL')} ${cuando}` : ''),
    el('td', null, que || 'evento', estado ? el('span', { class: estado === 'ok' ? 'pill pill-ok' : estado === 'denegado' || estado === 'error' ? 'pill pill-error' : 'pill' }, estado) : null),
    el('td', { class: 'mono' }, detalle));
}

function seccionAuditoria() {
  const cont = el('div', { class: 'scroll-x' });
  const limite = el('select', { class: 'campo campo-estrecho', id: 'aud-limite', 'aria-label': 'Cuántas líneas ver' },
    el('option', { value: '25' }, 'Últimas 25'), el('option', { value: '50', selected: true }, 'Últimas 50'), el('option', { value: '200' }, 'Últimas 200'));
  const cargar = async () => {
    reemplazar(cont, el('p', { class: 'ayuda' }, 'Cargando…'));
    try {
      const filas = await get(`/api/auditoria?limite=${encodeURIComponent(limite.value)}`);
      if (!filas.length) {
        reemplazar(cont, el('p', { class: 'ayuda' }, 'Todavía no hay eventos. Cada lectura, escritura y comando del agente queda registrado aquí, sin el contenido de tus archivos ni tus claves.'));
        return;
      }
      reemplazar(cont, el('table', { class: 'tabla-datos' },
        el('thead', null, el('tr', null, el('th', { scope: 'col' }, 'Cuándo'), el('th', { scope: 'col' }, 'Qué'), el('th', { scope: 'col' }, 'Detalle'))),
        el('tbody', null, ...[...filas].reverse().map(filaAuditoria))));
    } catch (e) {
      reemplazar(cont, bloqueError(e, { reintentar: cargar }));
    }
  };
  limite.addEventListener('change', cargar);
  cargar();
  return el('section', { class: 'sec', 'aria-labelledby': 'h-aud', id: 'sec-auditoria' },
    el('div', { class: 'sec-cab' }, el('h2', { id: 'h-aud' }, 'Auditoría'),
      el('p', null, 'Registro de lo que hizo el agente en tu PC. Vive en tu carpeta de datos y no sale de ahí.')),
    el('div', { class: 'fila' }, el('label', { for: 'aud-limite', class: 'solo-lectores' }, 'Cuántas líneas ver'), limite,
      boton('Actualizar', { clase: 'btn', icon: 'recargar', onclick: cargar })),
    cont);
}

// ---------- instalar ----------

function seccionInstalar() {
  const standalone = window.matchMedia('(display-mode: standalone)').matches;
  const nodos = [];
  if (standalone) nodos.push(el('p', null, 'Plan B ya corre como aplicación en su propia ventana.'));
  else if (instalador) {
    nodos.push(boton('Instalar Plan B', {
      clase: 'btn btn-primario',
      id: 'btn-instalar',
      onclick: async () => {
        instalador.prompt();
        await instalador.userChoice;
        instalador = null;
      },
    }));
  }
  return el('section', { class: 'sec', 'aria-labelledby': 'h-inst', id: 'sec-instalar' },
    el('div', { class: 'sec-cab' }, el('h2', { id: 'h-inst' }, 'Instalar como aplicación'),
      el('p', null, 'Instalada, Plan B se abre en su propia ventana y se ancla a la barra de tareas como cualquier programa.')),
    ...nodos,
    el('ol', { class: 'pasos-lista' },
      el('li', null, el('div', null, 'En Edge abre el menú de tres puntos, entra a Aplicaciones y elige Instalar este sitio como una aplicación. En Chrome usa el icono de instalar de la barra de direcciones.')),
      el('li', null, el('div', null, 'Acepta el nombre Plan B. Se abre una ventana sin barra de direcciones.')),
      el('li', null, el('div', null, 'Haz clic derecho sobre su icono en la barra de tareas y elige Anclar a la barra de tareas. Este paso lo haces tú; Plan B no puede hacerlo por ti.'))));
}

// ---------- vista ----------

export function renderAjustes(irA) {
  const raiz = document.getElementById('vista');
  vaciar(raiz);
  const menu = boton(null, { clase: 'btn-icono solo-estrecho', icon: 'menu', etiqueta: 'Abrir la barra lateral', onclick: () => nav.abrirLateral() });
  const contenido = el('div', { class: 'pagina-interior' }, el('h1', { class: 'pagina-titulo', id: 'titulo-ajustes' }, 'Ajustes'));
  const pintar = () => {
    const y = raiz.querySelector('.pagina')?.scrollTop || 0;
    vaciar(contenido);
    contenido.append(
      el('h1', { class: 'pagina-titulo', id: 'titulo-ajustes' }, 'Ajustes'),
      seccionClaves(pintar), seccionConectores(), seccionPrioridad(), seccionPreferencias(), seccionSalud(), seccionAuditoria(), seccionInstalar());
    const pagina = raiz.querySelector('.pagina');
    if (pagina) pagina.scrollTop = y;
    if (irA) document.getElementById(irA)?.scrollIntoView();
    irA = null;
  };
  raiz.append(el('div', { class: 'pagina-cab' }, menu), el('div', { class: 'pagina' }, contenido));
  pintar();
}
