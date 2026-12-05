// Agregar tu propia IA: cualquier API compatible con OpenAI, sin tocar código.
// Todo el DOM se arma con textContent (util.el): ningún dato del usuario ni del servidor se interpreta como HTML.
import { borrar, get, post } from './api.js';
import { confirmar } from './confirmar.js';
import { S, refrescarEstado } from './estado.js';
import { anunciar, boton, el, reemplazar, toast, vaciar } from './util.js';

const MAX_ID = 24;

export function generarId(texto, ocupados) {
  let base = String(texto || '')
    .normalize('NFD')
    .replace(/[̀-ͯ]/g, '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, MAX_ID - 3)
    .replace(/-+$/, '');
  if (base.length < 2) base = 'mi-ia';
  let id = base;
  for (let n = 2; ocupados.has(id); n += 1) id = `${base}-${n}`;
  return id;
}

function avisoError(e) {
  return `${e.que}. ${e.por_que ? `${e.por_que} ` : ''}${e.como || ''}`.trim();
}

function campoTexto({ id, etiqueta, ayuda, requerido, tipo = 'text', lista, placeholder }) {
  const input = el('input', {
    class: 'campo',
    type: tipo,
    id,
    autocomplete: 'off',
    spellcheck: 'false',
    autocapitalize: 'off',
    required: requerido,
    list: lista,
    placeholder,
    'aria-describedby': ayuda ? `${id}-ayuda` : undefined,
  });
  const caja = el('div', { class: 'campo-propio' },
    el('label', { for: id, class: 'etiqueta-campo' }, etiqueta, requerido ? el('span', { class: 'solo-lectores' }, ' (obligatorio)') : null),
    input,
    ayuda ? el('p', { class: 'ayuda', id: `${id}-ayuda` }, ayuda) : null);
  return { input, caja };
}

function casilla(id, texto, ayuda) {
  const input = el('input', { type: 'checkbox', id, 'aria-describedby': `${id}-ayuda` });
  return {
    input,
    caja: el('div', { class: 'campo-propio' },
      el('label', { for: id, class: 'fila' }, input, el('span', null, texto)),
      el('p', { class: 'ayuda', id: `${id}-ayuda` }, ayuda)),
  };
}

function formulario(info, previo, alCerrar, alGuardar) {
  const editando = !!previo;
  const idsOcupados = () => new Set(S.estado.proveedores.filter((p) => !editando || p.id !== previo.id).map((p) => p.id));

  const selPlantilla = el('select', { class: 'campo', id: 'ia-plantilla', 'aria-describedby': 'ia-plantilla-ayuda' },
    el('option', { value: '' }, 'Elige una plantilla…'),
    ...info.plantillas.map((p) => el('option', { value: p.clave }, p.etiqueta)));
  const plantilla = el('div', { class: 'campo-propio' },
    el('label', { for: 'ia-plantilla', class: 'etiqueta-campo' }, 'Plantilla'),
    selPlantilla,
    el('p', { class: 'ayuda', id: 'ia-plantilla-ayuda' }, 'Rellena la dirección por ti cuando se conoce con certeza. En las demás escribes la dirección que te da el proveedor.'));

  const nombre = campoTexto({ id: 'ia-nombre', etiqueta: 'Nombre', requerido: true });
  const url = campoTexto({
    id: 'ia-url',
    etiqueta: 'Dirección de la API (URL base)',
    requerido: true,
    tipo: 'text',
    ayuda: 'La base que termina en /v1 o similar, sin /chat/completions. Debe ser https; http solo si corre en tu PC (localhost o 127.0.0.1).',
  });
  const clave = campoTexto({
    id: 'ia-clave',
    etiqueta: 'Clave de la API',
    tipo: 'password',
    ayuda: editando
      ? 'Déjala vacía para conservar la que ya guardaste. Se guarda en tu PC y no se vuelve a mostrar.'
      : 'Se guarda en tu PC y no se vuelve a mostrar. Puede quedar vacía si el servidor no pide clave.',
  });
  const modelo = campoTexto({
    id: 'ia-modelo',
    etiqueta: 'Modelo',
    requerido: true,
    lista: 'ia-modelos',
    ayuda: 'Escribe el nombre exacto del modelo o pulsa «Detectar modelos» para elegirlo de la lista del servidor.',
  });
  const datalist = el('datalist', { id: 'ia-modelos' });
  const detectar = boton('Detectar modelos', { clase: 'btn btn-suave', icon: 'recargar' });
  const estadoDetectar = el('span', { class: 'ayuda', role: 'status' });

  const id = campoTexto({
    id: 'ia-id',
    etiqueta: 'Identificador',
    ayuda: 'Solo minúsculas, números y guiones (2 a 24). Se genera solo desde el nombre. La clave se guarda en la variable PLANB_KEY_ más este identificador.',
  });
  const sinClave = casilla('ia-sin-clave', 'Este servidor no necesita clave', 'Típico de LM Studio, vLLM o Ollama en tu red.');
  const local = casilla('ia-local', 'Corre en mi PC (local)', 'Solo cuenta como local si la dirección es localhost o 127.0.0.1. Solo entonces puede usarse en proyectos sensibles; si reenvía a una IA en la nube, no la marques.');
  const notaCampo = campoTexto({ id: 'ia-nota', etiqueta: 'Nota (opcional)' });
  const avanzado = el('details', { class: 'campo-propio' },
    el('summary', null, 'Opciones avanzadas'), id.caja, sinClave.caja, local.caja, notaCampo.caja);

  const resultado = el('p', { class: 'ayuda', role: 'status', id: 'ia-resultado' });
  const guardar = boton('Probar y guardar', { clase: 'btn btn-primario', icon: 'ok', tipo: 'submit' });
  const cancelar = boton('Cancelar', { clase: 'btn', onclick: () => alCerrar() });

  let idManual = editando;
  id.input.addEventListener('input', () => { idManual = true; });
  nombre.input.addEventListener('input', () => {
    if (!idManual) id.input.value = generarId(nombre.input.value, idsOcupados());
  });
  sinClave.input.addEventListener('change', () => {
    clave.input.disabled = sinClave.input.checked;
    if (sinClave.input.checked) clave.input.value = '';
  });
  selPlantilla.addEventListener('change', () => {
    const p = info.plantillas.find((x) => x.clave === selPlantilla.value);
    if (!p) return;
    if (p.nombre) {
      nombre.input.value = p.nombre;
      if (!idManual || !id.input.value) {
        id.input.value = generarId(p.id || p.nombre, idsOcupados());
        idManual = false;
      }
    }
    url.input.value = p.base || '';
    sinClave.input.checked = !!p.sin_clave;
    local.input.checked = !!p.local;
    clave.input.disabled = !!p.sin_clave;
    if (p.sin_clave) clave.input.value = '';
    if (p.sin_clave || p.local) avanzado.open = true;
    (p.escribir_url ? (p.nombre ? url.input : nombre.input) : modelo.input).focus();
  });

  if (previo) {
    nombre.input.value = previo.nombre;
    url.input.value = previo.base;
    modelo.input.value = previo.modelo;
    id.input.value = previo.id;
    id.input.readOnly = true;
    sinClave.input.checked = !!previo.sin_clave;
    local.input.checked = !!previo.local;
    clave.input.disabled = !!previo.sin_clave;
    notaCampo.input.value = previo.nota || '';
    for (const m of previo.modelos_sugeridos || []) datalist.appendChild(el('option', { value: m }));
    avanzado.open = true;
  }

  detectar.addEventListener('click', async () => {
    reemplazar(estadoDetectar, '');
    if (!url.input.value.trim()) {
      reemplazar(estadoDetectar, 'Escribe primero la dirección de la API.');
      url.input.focus();
      return;
    }
    detectar.disabled = true;
    reemplazar(estadoDetectar, 'Consultando al servidor…');
    try {
      const r = await post('/api/proveedores-propios/detectar', { base: url.input.value.trim(), clave: clave.input.value.trim() });
      vaciar(datalist);
      for (const m of r.modelos) datalist.appendChild(el('option', { value: m }));
      const texto = `${r.modelos.length} modelos encontrados. Elige uno en el campo Modelo.`;
      reemplazar(estadoDetectar, texto);
      anunciar(texto);
      modelo.input.focus();
    } catch (e) {
      reemplazar(estadoDetectar, avisoError(e));
    } finally {
      detectar.disabled = false;
    }
  });

  const form = el('form', { class: 'form-propio', novalidate: true, 'aria-labelledby': 'ia-titulo' },
    el('h3', { id: 'ia-titulo' }, editando ? `Editar ${previo.nombre}` : 'Agregar tu propia IA'),
    el('p', { class: 'ayuda' }, 'Funciona con cualquier servicio compatible con OpenAI: OpenAI, DeepSeek, Together, Fireworks, xAI, LM Studio, vLLM, LiteLLM, Ollama en otro equipo o un proxy.'),
    el('p', { class: 'ayuda' }, 'La dirección que pongas recibirá todo lo que envíes y tu clave. Los proyectos sensibles nunca la usan, salvo que corra en tu PC y lo marques.'),
    editando ? null : plantilla,
    nombre.caja, url.caja, clave.caja,
    el('div', { class: 'campo-propio' }, modelo.caja, datalist, el('div', { class: 'fila' }, detectar, estadoDetectar)),
    avanzado,
    el('div', { class: 'fila' }, guardar, cancelar),
    resultado);

  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const faltan = [['nombre', nombre], ['URL', url], ['modelo', modelo]].filter(([, c]) => !c.input.value.trim());
    if (faltan.length) {
      reemplazar(resultado, el('span', { class: 'pill pill-error' }, `Falta el ${faltan[0][0]}.`));
      faltan[0][1].input.focus();
      return;
    }
    const identificador = id.input.value.trim() || generarId(nombre.input.value, idsOcupados());
    const cuerpo = {
      id: identificador,
      nombre: nombre.input.value.trim(),
      base: url.input.value.trim(),
      modelo: modelo.input.value.trim(),
      modelos_sugeridos: [...datalist.querySelectorAll('option')].map((o) => o.value).slice(0, 30),
      tools: previo ? previo.tools : null,
      nota: notaCampo.input.value.trim(),
      local: local.input.checked,
      sin_clave: sinClave.input.checked,
    };
    const claveNueva = clave.input.value.trim();
    if (claveNueva && !cuerpo.sin_clave) cuerpo.clave = claveNueva;
    guardar.disabled = true;
    reemplazar(resultado, 'Guardando y probando…');
    try {
      await post('/api/proveedores-propios', cuerpo);
      clave.input.value = '';
      await refrescarEstado();
      reemplazar(resultado, 'Guardada. Probando con una petición mínima…');
      const r = await post('/api/salud', { proveedores: [identificador] });
      const prueba = r[0] || { ok: false, detalle: 'Sin respuesta.' };
      S.pruebas[identificador] = { ok: prueba.ok, segundos: prueba.segundos, detalle: prueba.detalle, ts: Date.now() };
      if (prueba.ok) {
        const texto = `${cuerpo.nombre} respondió en ${String(prueba.segundos).replace('.', ',')} s.`;
        toast(texto, 'ok', 5000);
        anunciar(texto);
        alGuardar();
        return;
      }
      const texto = `Se guardó, pero la prueba falló: ${prueba.detalle || 'sin detalle'}`;
      reemplazar(resultado, el('span', { class: 'pill pill-error' }, 'Falló'), ` ${texto} Corrige lo que haga falta y vuelve a pulsar «Probar y guardar».`);
      anunciar(texto);
    } catch (e) {
      reemplazar(resultado, el('span', { class: 'pill pill-error' }, 'No se guardó'), ` ${avisoError(e)}`);
    } finally {
      guardar.disabled = false;
    }
  });
  return { form, primero: editando ? url.input : selPlantilla };
}

// Sección «Agregar IA» y lista de las propias. `alCambiar` vuelve a pintar Ajustes.
export function seccionAgregarIA(alCambiar) {
  const panel = el('div', { id: 'panel-agregar-ia' });
  const lista = el('ul', { class: 'lista-filas', 'aria-label': 'Tus IAs propias' });
  const estadoLista = el('p', { class: 'ayuda', role: 'status' });
  const abrir = boton('＋ Agregar IA', { clase: 'btn btn-primario', id: 'btn-agregar-ia', 'aria-expanded': 'false', 'aria-controls': 'panel-agregar-ia' });
  let info = null;

  const cerrar = () => {
    vaciar(panel);
    abrir.setAttribute('aria-expanded', 'false');
    abrir.focus();
  };
  const mostrar = async (previo) => {
    try {
      info = info || (await get('/api/proveedores-propios'));
    } catch (e) {
      reemplazar(panel, el('p', { class: 'ayuda', role: 'alert' }, avisoError(e)));
      return;
    }
    const { form, primero } = formulario(info, previo, cerrar, () => alCambiar());
    reemplazar(panel, form);
    abrir.setAttribute('aria-expanded', 'true');
    primero.focus();
  };
  abrir.addEventListener('click', () => mostrar(null));

  const pintar = (propios, maximo) => {
    vaciar(lista);
    if (!propios.length) {
      reemplazar(estadoLista, 'Todavía no agregaste ninguna IA propia.');
      return;
    }
    reemplazar(estadoLista, `${propios.length} de ${maximo} IAs propias.`);
    for (const p of propios) {
      const quitar = boton('Quitar', { clase: 'btn btn-peligro', etiqueta: `Quitar ${p.nombre}` });
      quitar.addEventListener('click', async () => {
        const ok = await confirmar({
          titulo: `¿Quitar ${p.nombre}?`,
          texto: 'Se borra de Plan B junto con su clave guardada. La cuenta en el proveedor no se toca.',
          ok: 'Quitar',
          cancelar: 'Conservar',
          peligro: true,
        });
        if (!ok) return;
        try {
          await borrar(`/api/proveedores-propios/${encodeURIComponent(p.id)}`);
          toast(`${p.nombre} se quitó, con su clave.`, 'ok');
          anunciar(`${p.nombre} se quitó.`);
          await refrescarEstado();
          alCambiar();
        } catch (e) {
          toast(avisoError(e), 'error', 7000);
        }
      });
      const editar = boton('Editar', { clase: 'btn btn-suave', etiqueta: `Editar ${p.nombre}` });
      editar.addEventListener('click', () => mostrar(p));
      lista.appendChild(el('li', { class: 'fila-propia' },
        el('div', null, el('strong', null, p.nombre), el('span', { class: 'ayuda' }, ` · ${p.base} · modelo ${p.modelo}`)),
        el('div', { class: 'fila' }, editar, quitar)));
    }
  };

  get('/api/proveedores-propios').then((r) => {
    info = r;
    pintar(r.propios, r.maximo);
  }).catch((e) => reemplazar(estadoLista, avisoError(e)));

  return el('div', { class: 'agregar-ia' },
    el('div', { class: 'fila' }, abrir),
    estadoLista, lista, panel);
}
