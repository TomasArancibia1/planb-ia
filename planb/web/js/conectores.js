// Conectores: correo, calendario, Drive, hojas, archivos de oficina y servidores MCP.
// La pantalla solo muestra lo que el servidor le entrega: los secretos se escriben aquí, viajan
// una vez al servidor y no vuelven nunca (la ficha solo dice si ya hay uno guardado).
import { borrar, get, post, put } from './api.js';
import { confirmar } from './confirmar.js';
import { S, nav, proyectoActual } from './estado.js';
import {
  anunciar, bloqueError, boton, el, esperar, icono, interruptor, reemplazar, toast, vaciar,
} from './util.js';

export const RIESGO = {
  lectura: { texto: 'Solo lee', clase: 'pill', ayuda: 'Lee datos y no cambia nada.' },
  escritura: { texto: 'Cambia datos', clase: 'pill pill-aviso', ayuda: 'Crea o modifica algo. Te pide permiso cada vez.' },
  envio: { texto: 'Envía a otros', clase: 'pill pill-error', ayuda: 'Manda algo a otras personas. Te pide permiso cada vez.' },
};

const ESTADOS = {
  conectado: ['Conectado', 'pill pill-ok'],
  local: ['Listo, en tu PC', 'pill pill-ok'],
  pendiente: ['Pendiente', 'pill pill-aviso'],
  error: ['Con error', 'pill pill-error'],
  no_disponible: ['No disponible', 'pill pill-error'],
};

const LECTURAS = [
  ['auto', 'Leer sin preguntar'],
  ['preguntar', 'Preguntar siempre'],
];

let generacion = 0; // cada vez que se dibuja la pantalla; corta las esperas de una conexión anterior

const urlSegura = (u) => typeof u === 'string' && /^(https:\/\/|http:\/\/(127\.0\.0\.1|localhost)[:/])/.test(u);

function errorTexto(e) {
  return `${e.que || 'No se pudo'}. ${e.como || ''}`.trim();
}

// ---------- una tarjeta ----------

function bloqueEstado(c) {
  const e = c.estado || {};
  const nodos = [];
  if (c.estado_codigo === 'error' || c.estado_codigo === 'no_disponible') {
    const partes = String(e.detalle || '').split(/\s*(?:Por qué:|Cómo se arregla:)\s*/);
    nodos.push(bloqueError({ que: partes[0] || 'Falló', por_que: partes[1], como: partes[2] || 'Pulsa Probar para volver a comprobar.' }));
  } else {
    if (e.cuenta) nodos.push(el('p', { class: 'conector-cuenta' }, 'Cuenta: ', el('strong', null, e.cuenta)));
    if (e.detalle) nodos.push(el('p', { class: 'ayuda' }, e.detalle));
    if (!e.conectado && (e.pendientes || []).length) {
      nodos.push(el('div', null, el('p', { class: 'etiqueta-campo' }, 'Falta para quedar listo'),
        el('ul', { class: 'conector-pendientes' }, ...e.pendientes.map((p) => el('li', null, p)))));
    }
  }
  return nodos;
}

function listaHerramientas(c) {
  if (!(c.herramientas || []).length) {
    return el('p', { class: 'ayuda' }, c.estado_codigo === 'conectado' || c.estado_codigo === 'local'
      ? 'Este conector no ofrece herramientas ahora mismo.'
      : 'Conéctalo para ver qué puede hacer el modelo con él.');
  }
  return el('details', { class: 'conector-herr' },
    el('summary', null, `Qué puede hacer el modelo (${c.herramientas.length})`),
    el('ul', { class: 'conector-herr-lista' }, ...c.herramientas.map((h) => {
      const r = RIESGO[h.riesgo] || RIESGO.lectura;
      return el('li', null,
        el('span', { class: r.clase }, r.texto),
        el('div', null, el('strong', { class: 'mono' }, h.nombre), el('p', { class: 'ayuda' }, h.descripcion || r.ayuda)));
    })));
}

function campoFormulario(c, campo) {
  const id = `cf-${c.id}-${campo.nombre}`;
  const comun = { class: 'campo', id, 'aria-describedby': `${id}-ayuda`, spellcheck: 'false' };
  let ctrl;
  if (campo.tipo === 'lista') {
    ctrl = el('textarea', { ...comun, rows: '3', autocomplete: 'off' });
    ctrl.value = campo.secreto ? '' : campo.valor || '';
  } else {
    ctrl = el('input', {
      ...comun,
      type: campo.secreto ? 'password' : campo.tipo === 'url' ? 'url' : 'text',
      autocomplete: campo.secreto ? 'new-password' : 'off',
      placeholder: campo.secreto && campo.configurado ? 'Ya guardado. Déjalo vacío para conservarlo.' : '',
    });
    ctrl.value = campo.secreto ? '' : campo.valor || '';
  }
  ctrl.dataset.campo = campo.nombre;
  return {
    ctrl,
    nodo: el('div', { class: 'conector-campo' },
      el('label', { for: id, class: 'etiqueta-campo' }, campo.etiqueta, campo.requerido ? el('span', { class: 'req', 'aria-hidden': 'true' }, ' *') : null),
      ctrl,
      el('p', { class: 'ayuda', id: `${id}-ayuda` }, campo.ayuda || (campo.secreto ? 'Se guarda cifrado en tu PC y no se vuelve a mostrar.' : ''))),
  };
}

function panelAutorizar(url) {
  const enlace = el('a', { class: 'btn btn-primario', href: urlSegura(url) ? url : '#', target: '_blank', rel: 'noopener noreferrer' }, 'Abrir la página de autorización');
  return el('div', { class: 'conector-paso', role: 'status' },
    el('p', null, el('strong', null, 'Falta un paso: autoriza en la otra pestaña.')),
    el('p', { class: 'ayuda' }, 'Plan B abrió la página del servicio en una pestaña nueva. Si no se abrió sola, pulsa el botón. Cuando aceptes los permisos, esta tarjeta pasará a «Conectado» sin que hagas nada más.'),
    el('div', { class: 'fila' }, enlace));
}

function tarjeta(c, ctx) {
  const [textoEstado, claseEstado] = ESTADOS[c.estado_codigo] || ESTADOS.pendiente;
  const conectado = c.estado_codigo === 'conectado' || c.estado_codigo === 'local';
  const idTitulo = `h-con-${c.id}`;
  const zonaMensajes = el('div', { class: 'conector-mensajes', role: 'status' });
  const zonaForm = el('div', { class: 'conector-form-zona', hidden: true });

  const cambiar = async (cuerpo, aviso) => {
    try {
      await put(`/api/conectores/${encodeURIComponent(c.id)}`, cuerpo);
      if (aviso) toast(aviso, 'ok', 2500);
      anunciar(aviso || 'Cambio guardado.');
      await ctx.recargar();
      return true;
    } catch (e) {
      toast(errorTexto(e), 'error', 7000);
      return false;
    }
  };

  const activo = interruptor({
    id: `act-${c.id}`,
    etiqueta: `Activo: ${c.nombre}`,
    activo: !!c.activo,
    onchange: async (v) => {
      const ok = await cambiar({ activo: v }, v ? `${c.nombre} activado.` : `${c.nombre} desactivado: el modelo ya no lo ve.`);
      if (!ok) activo.setAttribute('aria-checked', v ? 'false' : 'true');
    },
  });
  if (!conectado) {
    activo.disabled = true;
    activo.title = 'Conéctalo primero';
  }

  const selLectura = el('select', { class: 'campo campo-medio', id: `lec-${c.id}`, 'aria-describedby': `lec-${c.id}-ayuda` },
    ...LECTURAS.map(([v, t]) => el('option', { value: v, selected: c.lectura === v }, t)));
  selLectura.addEventListener('change', () => cambiar({ lectura: selLectura.value },
    selLectura.value === 'auto' ? 'El modelo leerá de este conector sin preguntarte.' : 'Plan B te preguntará antes de cada lectura.'));

  const porDefecto = c.lectura_por_defecto === 'auto'
    ? 'Por defecto lee sin preguntar porque solo toca archivos de tu proyecto.'
    : 'Por defecto pregunta porque leer ya expone datos personales.';

  const btnProbar = boton('Probar', { clase: 'btn btn-suave', icon: 'recargar' });
  btnProbar.addEventListener('click', async () => {
    btnProbar.disabled = true;
    reemplazar(zonaMensajes, el('p', { class: 'ayuda' }, 'Probando con una llamada mínima real…'));
    try {
      const r = await post(`/api/conectores/${encodeURIComponent(c.id)}/probar`);
      reemplazar(zonaMensajes, el('p', { class: r.ok ? 'conector-ok' : 'conector-mal' }, (r.ok ? 'Funciona. ' : 'No funciona. ') + (r.detalle || '')));
      anunciar(r.ok ? 'La prueba salió bien.' : 'La prueba falló.');
    } catch (e) {
      reemplazar(zonaMensajes, bloqueError(e));
    } finally {
      btnProbar.disabled = false;
    }
  });

  const acciones = [];
  if (!c.siempre_listo && c.campos.length) {
    const btnConectar = boton(conectado ? 'Cambiar datos de conexión' : 'Conectar', { clase: conectado ? 'btn' : 'btn btn-primario', icon: 'candado', 'aria-expanded': 'false' });
    btnConectar.addEventListener('click', () => {
      const abierto = !zonaForm.hidden;
      zonaForm.hidden = abierto;
      btnConectar.setAttribute('aria-expanded', abierto ? 'false' : 'true');
      if (!abierto) {
        reemplazar(zonaForm, formulario(c, ctx, zonaMensajes, () => { zonaForm.hidden = true; }));
        zonaForm.querySelector('input, textarea')?.focus();
      }
    });
    acciones.push(btnConectar);
  }
  acciones.push(btnProbar);
  if (!c.siempre_listo && c.estado_codigo !== 'no_disponible') {
    acciones.push(boton('Desconectar', {
      clase: 'btn btn-peligro',
      onclick: async () => {
        const ok = await confirmar({
          titulo: `¿Desconectar ${c.nombre}?`,
          texto: 'Plan B borra los tokens y las claves guardadas de este conector. Tus datos en el servicio no se tocan. Para volver a usarlo tendrás que conectarlo otra vez.',
          ok: 'Desconectar',
          cancelar: 'Conservar',
          peligro: true,
        });
        if (!ok) return;
        try {
          await post(`/api/conectores/${encodeURIComponent(c.id)}/desconectar`);
          toast(`${c.nombre} desconectado.`, 'ok');
          await ctx.recargar();
        } catch (e) {
          toast(errorTexto(e), 'error', 7000);
        }
      },
    }));
  }
  if (ctx.extraAcciones) acciones.push(...ctx.extraAcciones(c));

  const lectura = c.estado_codigo === 'no_disponible' ? null : el('div', { class: 'conector-lectura' },
    el('label', { for: `lec-${c.id}`, class: 'etiqueta-campo' }, 'Cuando el modelo quiere leer'),
    selLectura,
    el('p', { class: 'ayuda', id: `lec-${c.id}-ayuda` }, `${porDefecto} Escribir y enviar piden tu permiso siempre, una acción por vez.`));

  return el('li', { class: 'conector', datos: { id: c.id, estado: c.estado_codigo } },
    el('article', { 'aria-labelledby': idTitulo },
      el('header', { class: 'conector-cab' },
        el('div', { class: 'conector-titulo' },
          el('h3', { id: idTitulo }, c.nombre),
          el('span', { class: claseEstado }, textoEstado),
          !c.local && c.estado_codigo !== 'no_disponible' ? el('span', { class: 'pill', title: 'En un proyecto sensible este conector no se usa' }, icono('candado', 12), 'Fuera de proyectos sensibles') : null),
        c.estado_codigo === 'no_disponible' ? null : el('div', { class: 'conector-activo' }, el('label', { for: `act-${c.id}` }, 'Activo'), activo)),
      c.descripcion ? el('p', null, c.descripcion) : null,
      ...bloqueEstado(c),
      lectura,
      listaHerramientas(c),
      el('div', { class: 'fila' }, ...acciones),
      zonaForm,
      zonaMensajes));
}

// ---------- conectar ----------

function formulario(c, ctx, zonaMensajes, alCerrar) {
  const form = el('form', { class: 'conector-form', novalidate: true, 'aria-label': `Datos para conectar ${c.nombre}` });
  const controles = [];
  for (const campo of c.campos) {
    const { ctrl, nodo } = campoFormulario(c, campo);
    controles.push(ctrl);
    form.appendChild(nodo);
  }
  const enviar = boton('Guardar y conectar', { clase: 'btn btn-primario', tipo: 'submit' });
  const error = el('div', { role: 'alert' });
  form.append(error, el('div', { class: 'fila' }, enviar, boton('Cancelar', { clase: 'btn', onclick: alCerrar })));
  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const campos = {};
    for (const ctrl of controles) {
      const v = ctrl.value.trim();
      if (v) campos[ctrl.dataset.campo] = v;
    }
    enviar.disabled = true;
    vaciar(error);
    try {
      const r = await post(`/api/conectores/${encodeURIComponent(c.id)}/conectar`, { campos });
      for (const ctrl of controles) ctrl.value = ''; // el secreto no se queda en la página
      alCerrar();
      if (r.abrir_url) {
        reemplazar(zonaMensajes, panelAutorizar(r.abrir_url));
        if (urlSegura(r.abrir_url)) window.open(r.abrir_url, '_blank', 'noopener,noreferrer');
        anunciar('Falta autorizar en la página del servicio.');
        ctx.esperarConexion(c.id);
      } else {
        toast(`${c.nombre} conectado.`, 'ok');
        anunciar(`${c.nombre} conectado.`);
        await ctx.recargar();
      }
    } catch (e) {
      reemplazar(error, bloqueError(e));
    } finally {
      enviar.disabled = false;
    }
  });
  return form;
}

// ---------- servidores MCP ----------

function listaArgumentos(texto) {
  return texto.split('\n').map((l) => l.trim()).filter(Boolean);
}

function formularioMcp(datosMcp, alAgregar) {
  const presets = datosMcp.presets || [];
  let actual = null; // el ejemplo elegido, si hay uno
  const nombre = el('input', { class: 'campo', id: 'mcp-nombre', type: 'text', autocomplete: 'off', maxlength: '60', spellcheck: 'false', 'aria-describedby': 'mcp-nombre-ayuda' });
  const tipo = el('select', { class: 'campo campo-medio', id: 'mcp-tipo' },
    el('option', { value: 'stdio' }, 'Programa en este PC (stdio)'), el('option', { value: 'http' }, 'Servidor en internet (http)'));
  const comando = el('input', { class: 'campo', id: 'mcp-comando', type: 'text', autocomplete: 'off', spellcheck: 'false', placeholder: 'npx' });
  const argumentos = el('textarea', { class: 'campo', id: 'mcp-args', rows: '3', spellcheck: 'false', autocomplete: 'off', 'aria-describedby': 'mcp-args-ayuda' });
  const ayudaArgs = el('p', { class: 'ayuda', id: 'mcp-args-ayuda' }, 'Un argumento por línea. No pegues claves aquí: van en variables de entorno.');
  const url = el('input', { class: 'campo', id: 'mcp-url', type: 'url', autocomplete: 'off', spellcheck: 'false', placeholder: 'https://…' });
  const permitirHttp = el('input', { type: 'checkbox', id: 'mcp-http' });
  const filaHttp = el('div', { class: 'conector-campo', hidden: true },
    el('label', { for: 'mcp-http' }, permitirHttp, ' Permito esta conexión sin cifrar (http://)'),
    el('p', { class: 'ayuda' }, 'Solo para servidores en tu propio PC o red de confianza: el token viajaría en claro.'));
  const token = el('input', { class: 'campo', id: 'mcp-token', type: 'password', autocomplete: 'new-password', spellcheck: 'false' });
  const etiquetaToken = el('label', { for: 'mcp-token', class: 'etiqueta-campo' }, 'Token (opcional)');
  const ayudaToken = el('p', { class: 'ayuda' }, 'Si el servidor lo pide. Se guarda cifrado en tu PC y no se vuelve a mostrar.');
  const campoToken = el('div', { class: 'conector-campo' }, etiquetaToken, token, ayudaToken);
  const zonaVars = el('div', { class: 'conector-campo' });
  const entorno = el('textarea', { class: 'campo', id: 'mcp-entorno', rows: '2', spellcheck: 'false', autocomplete: 'off', 'aria-describedby': 'mcp-entorno-ayuda' });
  const campoEntorno = el('details', { class: 'conector-mcp-alta' },
    el('summary', null, 'Variables de entorno adicionales'),
    el('div', { class: 'conector-campo' }, el('label', { for: 'mcp-entorno', class: 'etiqueta-campo' }, 'NOMBRE=valor, una por línea'), entorno,
      el('p', { class: 'ayuda', id: 'mcp-entorno-ayuda' }, 'Se guardan cifradas y no se vuelven a mostrar. Solo para programas (stdio).')));
  const infoPreset = el('div', { class: 'conector-mensajes', role: 'status' });
  const error = el('div', { role: 'alert' });
  const enviar = boton('Agregar servidor', { clase: 'btn btn-primario', tipo: 'submit' });
  let varsInputs = [];

  const grupoStdio = el('div', null,
    el('div', { class: 'conector-campo-doble' },
      el('div', { class: 'conector-campo' }, el('label', { for: 'mcp-comando', class: 'etiqueta-campo' }, 'Comando'), comando,
        el('p', { class: 'ayuda' }, 'El programa que arranca el servidor. Corre en tu PC con tus permisos.')),
      el('div', { class: 'conector-campo' }, el('label', { for: 'mcp-args', class: 'etiqueta-campo' }, 'Argumentos'), argumentos, ayudaArgs)),
    zonaVars, campoEntorno);
  const grupoHttp = el('div', { hidden: true },
    el('div', { class: 'conector-campo' }, el('label', { for: 'mcp-url', class: 'etiqueta-campo' }, 'Dirección del servidor'), url), filaHttp);
  const mostrar = () => {
    const http = tipo.value === 'http';
    grupoStdio.hidden = http;
    grupoHttp.hidden = !http;
    filaHttp.hidden = !(http && /^http:\/\//i.test(url.value.trim()));
    // El token solo aplica a servidores http; si el ejemplo elegido dice que no lleva, se oculta.
    campoToken.hidden = !http || (actual !== null && !actual.token);
  };
  tipo.addEventListener('change', mostrar);
  url.addEventListener('input', mostrar);

  const pintarVariables = (vars) => {
    vaciar(zonaVars);
    varsInputs = [];
    for (const v of vars) {
      const id = `mcp-var-${v.nombre}`;
      const ctrl = el('input', { class: 'campo', id, type: v.secreto === false ? 'text' : 'password', autocomplete: 'new-password', spellcheck: 'false', datos: { variable: v.nombre } });
      varsInputs.push({ ctrl, requerido: !!v.requerido });
      zonaVars.append(
        el('label', { for: id, class: 'etiqueta-campo' }, v.etiqueta || v.nombre, v.requerido ? el('span', { class: 'req', 'aria-hidden': 'true' }, ' *') : null),
        ctrl,
        el('p', { class: 'ayuda' }, `Variable ${v.nombre}. Se guarda cifrada en tu PC y no se vuelve a mostrar.`));
    }
  };

  let selPreset = null;
  if (presets.length) {
    selPreset = el('select', { class: 'campo campo-medio', id: 'mcp-preset', 'aria-describedby': 'mcp-preset-ayuda' },
      el('option', { value: '' }, 'Empezar desde un ejemplo…'),
      ...presets.map((p, i) => el('option', { value: String(i) }, p.nombre || p.id || `Ejemplo ${i + 1}`)));
    selPreset.addEventListener('change', () => {
      const p = presets[Number(selPreset.value)];
      actual = p || null;
      vaciar(infoPreset);
      if (!p) { pintarVariables([]); mostrar(); return; }
      nombre.value = p.nombre || '';
      tipo.value = p.tipo === 'http' ? 'http' : 'stdio';
      comando.value = p.comando || '';
      argumentos.value = Array.isArray(p.args) ? p.args.join('\n') : '';
      url.value = p.url || '';
      pintarVariables(Array.isArray(p.variables) ? p.variables : []);
      ayudaArgs.textContent = p.args_usuario || 'Un argumento por línea. No pegues claves aquí: van en variables de entorno.';
      if (p.token) {
        etiquetaToken.textContent = p.token.etiqueta || 'Token';
        ayudaToken.textContent = p.token.ayuda || 'Se guarda cifrado en tu PC y no se vuelve a mostrar.';
      }
      const notas = [];
      if (p.advertencia) notas.push(el('p', { class: 'ayuda' }, p.advertencia));
      if (p.requiere?.detalle && p.requiere.detalle !== 'Nada que instalar.') {
        const falta = p.programa_disponible === false;
        notas.push(el('p', { class: falta ? 'conector-mal' : 'ayuda' }, `${falta ? 'No encuentro ' + p.requiere.programa + ' en este PC. ' : 'Requiere: '}${p.requiere.detalle}`));
      }
      if (p.sin_verificar?.length) notas.push(el('p', { class: 'ayuda' }, `Sin verificar: ${p.sin_verificar.join(' ')}`));
      if (p.documentacion && urlSegura(p.documentacion)) {
        notas.push(el('p', { class: 'ayuda' }, 'Documentación: ', el('a', { href: p.documentacion, target: '_blank', rel: 'noopener noreferrer' }, p.documentacion)));
      }
      reemplazar(infoPreset, ...notas);
      mostrar();
    });
  }

  const form = el('form', { class: 'conector-form', novalidate: true, 'aria-label': 'Agregar un servidor MCP' },
    selPreset ? el('div', { class: 'conector-campo' }, el('label', { for: 'mcp-preset', class: 'etiqueta-campo' }, 'Ejemplos'), selPreset,
      el('p', { class: 'ayuda', id: 'mcp-preset-ayuda' }, 'Rellenan el formulario; revisa los datos antes de agregar.'), infoPreset) : null,
    el('div', { class: 'conector-campo' }, el('label', { for: 'mcp-nombre', class: 'etiqueta-campo' }, 'Nombre', el('span', { class: 'req', 'aria-hidden': 'true' }, ' *')), nombre,
      el('p', { class: 'ayuda', id: 'mcp-nombre-ayuda' }, 'Las herramientas del servidor llevarán este nombre.')),
    el('div', { class: 'conector-campo' }, el('label', { for: 'mcp-tipo', class: 'etiqueta-campo' }, 'Tipo'), tipo),
    grupoStdio, grupoHttp, campoToken,
    error, el('div', { class: 'fila' }, enviar));
  campoToken.hidden = true;

  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    vaciar(error);
    const cuerpo = { nombre: nombre.value.trim(), tipo: tipo.value };
    if (actual?.id) cuerpo.preset = actual.id;
    if (tipo.value === 'stdio') {
      cuerpo.comando = comando.value.trim();
      cuerpo.args = listaArgumentos(argumentos.value);
      const env = {};
      for (const { ctrl } of varsInputs) if (ctrl.value.trim()) env[ctrl.dataset.variable] = ctrl.value.trim();
      for (const linea of listaArgumentos(entorno.value)) {
        const k = linea.split('=', 1)[0].trim();
        if (k) env[k] = linea.slice(linea.indexOf('=') + 1);
      }
      if (Object.keys(env).length) cuerpo.entorno = env;
      const falta = varsInputs.find(({ ctrl, requerido }) => requerido && !ctrl.value.trim());
      if (falta) {
        reemplazar(error, bloqueError({ que: 'Falta un dato.', por_que: `${falta.ctrl.dataset.variable} es obligatorio para este servidor.`, como: 'Escríbelo y vuelve a pulsar Agregar.' }));
        falta.ctrl.focus();
        return;
      }
    } else {
      cuerpo.url = url.value.trim();
      if (permitirHttp.checked && /^http:\/\//i.test(cuerpo.url)) cuerpo.permitir_http = true;
      if (token.value.trim()) cuerpo.token = token.value.trim();
    }
    if (tipo.value === 'stdio') {
      const ok = await confirmar({
        titulo: '¿Ejecutar este programa en tu PC?',
        texto: `Plan B va a arrancar «${[cuerpo.comando, ...cuerpo.args].join(' ')}» con tus permisos de usuario cada vez que use este servidor. Agrega solo programas en los que confíes.`,
        ok: 'Agregar y confiar',
        cancelar: 'Cancelar',
        peligro: true,
      });
      if (!ok) return;
    }
    enviar.disabled = true;
    try {
      const r = await post('/api/mcp/servidores', cuerpo);
      for (const { ctrl } of varsInputs) ctrl.value = '';
      token.value = '';
      entorno.value = '';
      toast(`Servidor ${cuerpo.nombre} agregado.`, 'ok');
      anunciar(`Servidor ${cuerpo.nombre} agregado.`);
      for (const aviso of (r?.advertencias || []).slice(0, 3)) toast(aviso, 'info', 12000);
      await alAgregar();
    } catch (e) {
      reemplazar(error, bloqueError(e));
    } finally {
      enviar.disabled = false;
    }
  });
  return form;
}

function idServidor(f, servidores) {
  const bruto = f.id.replace(/^mcp_/, '');
  const r = (servidores || []).find((s) => [s.id, s.nombre].filter(Boolean).some((v) => v === f.id || `mcp_${v}` === f.id));
  return r ? (r.id ?? r.nombre) : bruto;
}

function seccionMcp(fichas, datosMcp, ctx) {
  const lista = el('ul', { class: 'lista-conectores' });
  const extra = (f) => [boton('Quitar', {
    clase: 'btn btn-peligro',
    onclick: async () => {
      const ok = await confirmar({
        titulo: `¿Quitar el servidor ${f.nombre}?`,
        texto: 'Plan B deja de usarlo y borra su token. El programa o servicio no se desinstala.',
        ok: 'Quitar',
        cancelar: 'Conservar',
        peligro: true,
      });
      if (!ok) return;
      try {
        await borrar(`/api/mcp/servidores/${encodeURIComponent(idServidor(f, datosMcp.servidores))}`);
        toast(`Servidor ${f.nombre} quitado.`, 'ok');
        await ctx.recargar();
      } catch (e) {
        toast(errorTexto(e), 'error', 7000);
      }
    },
  })];
  const ctxMcp = { ...ctx, extraAcciones: extra };
  for (const f of fichas) lista.appendChild(tarjeta({ ...f, siempre_listo: true, campos: [] }, ctxMcp));
  const cuerpo = [];
  if (!datosMcp.disponible) {
    cuerpo.push(bloqueError({
      que: 'Los servidores MCP no están disponibles.',
      por_que: 'El módulo de MCP no se pudo cargar al iniciar Plan B.',
      como: 'Reinstala Plan B o mira el final de planb.log en tu carpeta de datos.',
    }));
  } else {
    cuerpo.push(fichas.length ? lista : el('p', { class: 'ayuda' }, 'Todavía no agregaste ningún servidor.'));
    cuerpo.push(el('details', { class: 'conector-mcp-alta', open: !fichas.length },
      el('summary', null, 'Agregar un servidor MCP'),
      formularioMcp(datosMcp, ctx.recargar)));
  }
  return el('section', { class: 'sec', 'aria-labelledby': 'h-mcp', id: 'sec-mcp' },
    el('div', { class: 'sec-cab' }, el('h2', { id: 'h-mcp' }, 'Servidores MCP'),
      el('p', null, 'MCP es un estándar abierto para darle herramientas a un modelo: archivos, bases de datos, navegadores, servicios. Cada servidor que agregues aparece aquí como un conector, con los mismos permisos: leer según tu política, escribir y enviar siempre con tu aprobación.')),
    ...cuerpo);
}

// ---------- la pantalla ----------

export function renderConectores(irA) {
  const raiz = document.getElementById('vista');
  vaciar(raiz);
  const yo = ++generacion;
  const menu = boton(null, { clase: 'btn-icono solo-estrecho', icon: 'menu', etiqueta: 'Abrir la barra lateral', onclick: () => nav.abrirLateral() });
  const contenido = el('div', { class: 'pagina-interior' });
  raiz.append(el('div', { class: 'pagina-cab' }, menu), el('div', { class: 'pagina' }, contenido));

  const ctx = {
    async recargar() {
      await pintar(false);
    },
    async esperarConexion(cid) {
      for (let i = 0; i < 150; i++) {
        await esperar(2000);
        if (yo !== generacion || S.vista !== 'conectores') return;
        try {
          const todos = await get('/api/conectores');
          const c = todos.find((x) => x.id === cid);
          if (c && c.estado && c.estado.conectado) {
            toast(`${c.nombre} conectado.`, 'ok');
            anunciar(`${c.nombre} conectado.`);
            await pintar(false);
            return;
          }
        } catch {
          return;
        }
      }
    },
  };

  async function pintar(primera) {
    const y = raiz.querySelector('.pagina')?.scrollTop || 0;
    let fichas;
    let datosMcp;
    try {
      [fichas, datosMcp] = await Promise.all([
        get('/api/conectores'),
        get('/api/mcp/servidores').catch(() => ({ disponible: false, servidores: [], presets: [] })),
      ]);
    } catch (e) {
      reemplazar(contenido, el('h1', { class: 'pagina-titulo', id: 'titulo-conectores' }, 'Conectores'), bloqueError(e, { reintentar: () => pintar(true) }));
      return;
    }
    if (yo !== generacion) return;
    const proy = proyectoActual();
    const aviso = proy.sensible
      ? el('div', { class: 'aprob-aviso', role: 'note' }, icono('candado', 18),
        el('div', null, el('strong', null, `El proyecto «${proy.nombre}» es sensible.`),
          el('p', null, 'En proyectos sensibles solo hablan los modelos locales y los conectores externos (correo, calendario, Drive, MCP) quedan desactivados: el modelo ni los ve. Solo funciona la oficina local, que no sale de tu PC.')))
      : el('p', { class: 'ayuda' }, icono('candado', 14), ' En los proyectos marcados como sensibles los conectores externos quedan desactivados; solo funciona la oficina local.');
    const normales = fichas.filter((f) => f.tipo !== 'mcp');
    const mcp = fichas.filter((f) => f.tipo === 'mcp');
    const grid = el('ul', { class: 'lista-conectores' }, ...normales.map((f) => tarjeta(f, ctx)));
    reemplazar(contenido,
      el('h1', { class: 'pagina-titulo', id: 'titulo-conectores' }, 'Conectores'),
      el('section', { class: 'sec', 'aria-labelledby': 'h-con' },
        el('div', { class: 'sec-cab' }, el('h2', { id: 'h-con' }, 'Tus servicios'),
          el('p', null, 'Con un conector, el modelo puede leer tu correo, tu calendario, tu Drive y tus hojas, y trabajar con archivos de Excel, Word y PDF. Tú mandas: leer lo decides con la política de cada tarjeta; escribir y enviar piden tu permiso cada vez, mostrándote el texto completo.')),
        aviso,
        normales.length ? grid : el('p', { class: 'ayuda' }, 'No hay conectores disponibles.')),
      seccionMcp(mcp, datosMcp, ctx));
    const pagina = raiz.querySelector('.pagina');
    if (pagina && !primera) pagina.scrollTop = y;
    if (irA && primera) document.getElementById(irA)?.scrollIntoView();
  }

  reemplazar(contenido, el('h1', { class: 'pagina-titulo', id: 'titulo-conectores' }, 'Conectores'), el('p', { class: 'ayuda', role: 'status' }, 'Cargando conectores…'));
  pintar(true);
}

