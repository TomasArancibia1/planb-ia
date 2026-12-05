// Cliente HTTP del contrato de Plan B. Lleva la cabecera CSRF en todo lo que cambia estado
// y entrega los errores siempre en tres partes (qué pasó, por qué, cómo se arregla).

const CAMBIA_ESTADO = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);
let csrf = null;

export class ErrorApi extends Error {
  constructor({ que, por_que, como, codigo, status }) {
    super(que || 'Error');
    this.que = que;
    this.por_que = por_que;
    this.como = como;
    this.codigo = codigo || 'error';
    this.status = status ?? null;
  }
}

export function fijarCsrf(valor) {
  csrf = valor;
}

function avisar(nombre) {
  window.dispatchEvent(new CustomEvent(nombre));
}

function errorDeRed() {
  return new ErrorApi({
    que: 'Plan B no responde',
    por_que: 'El servidor local no está corriendo o se cerró.',
    como: 'Abre Plan B desde el acceso directo. Cuando vuelva a abrir, pulsa Reintentar.',
    codigo: 'sin_conexion',
  });
}

async function errorDeRespuesta(resp) {
  let cuerpo = null;
  try {
    cuerpo = await resp.json();
  } catch {
    cuerpo = null;
  }
  const e = cuerpo && cuerpo.error ? cuerpo.error : {};
  if (resp.status === 401) {
    avisar('planb:sesion-caida');
    return new ErrorApi({
      que: e.que || 'Tu sesión se cerró',
      por_que: e.por_que || 'La cookie de acceso venció o se borró.',
      como: e.como || 'Abre Plan B de nuevo desde el acceso directo.',
      codigo: 'sesion',
      status: 401,
    });
  }
  return new ErrorApi({
    que: e.que || `El servidor respondió con el error ${resp.status}`,
    por_que: e.por_que || 'La respuesta no trajo una explicación.',
    como: e.como || 'Vuelve a intentarlo. Si se repite, revisa el registro de auditoría en Ajustes.',
    codigo: e.codigo || `http_${resp.status}`,
    status: resp.status,
  });
}

function cabeceras(metodo, extra) {
  const h = { Accept: 'application/json', ...extra };
  if (CAMBIA_ESTADO.has(metodo) && csrf) h['X-Planb-CSRF'] = csrf;
  return h;
}

export async function api(metodo, ruta, cuerpo, { reintentoCsrf = true } = {}) {
  const init = { method: metodo, credentials: 'same-origin', headers: cabeceras(metodo) };
  if (cuerpo !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(cuerpo);
  }
  let resp;
  try {
    resp = await fetch(ruta, init);
  } catch {
    avisar('planb:sin-conexion');
    throw errorDeRed();
  }
  if (!resp.ok) {
    const err = await errorDeRespuesta(resp);
    if (resp.status === 403 && reintentoCsrf && /csrf/i.test(err.codigo + ' ' + err.que)) {
      await cargarEstado();
      return api(metodo, ruta, cuerpo, { reintentoCsrf: false });
    }
    throw err;
  }
  if (resp.status === 204) return null;
  const tipo = resp.headers.get('content-type') || '';
  return tipo.includes('json') ? resp.json() : null;
}

export const get = (ruta) => api('GET', ruta);
export const post = (ruta, cuerpo = {}) => api('POST', ruta, cuerpo);
export const put = (ruta, cuerpo) => api('PUT', ruta, cuerpo);
export const patch = (ruta, cuerpo) => api('PATCH', ruta, cuerpo);
export const borrar = (ruta) => api('DELETE', ruta);

export async function cargarEstado() {
  const e = await api('GET', '/api/estado');
  if (e && e.csrf) csrf = e.csrf;
  return e;
}

// Lee un stream SSE enviado por POST (EventSource no admite cuerpo ni cabeceras).
export async function streamMensajes(chatId, cuerpo, onEvento, { senal } = {}) {
  let resp;
  try {
    resp = await fetch(`/api/chats/${encodeURIComponent(chatId)}/mensajes`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: cabeceras('POST', { Accept: 'text/event-stream', 'Content-Type': 'application/json' }),
      body: JSON.stringify(cuerpo),
      signal: senal,
    });
  } catch (e) {
    if (e && e.name === 'AbortError') throw e;
    avisar('planb:sin-conexion');
    throw errorDeRed();
  }
  if (!resp.ok) throw await errorDeRespuesta(resp);
  if (!resp.body) throw errorDeRed();

  const lector = resp.body.getReader();
  const decodificador = new TextDecoder('utf-8');
  let buf = '';
  let terminado = false;
  const procesar = (bloque) => {
    let tipo = 'message';
    const datos = [];
    for (const linea of bloque.split(/\r?\n/)) {
      if (!linea || linea.startsWith(':')) continue;
      const i = linea.indexOf(':');
      const campo = i < 0 ? linea : linea.slice(0, i);
      const valor = i < 0 ? '' : linea.slice(i + 1).replace(/^ /, '');
      if (campo === 'event') tipo = valor;
      else if (campo === 'data') datos.push(valor);
    }
    if (!datos.length) return;
    let payload;
    try {
      payload = JSON.parse(datos.join('\n'));
    } catch {
      return;
    }
    if (tipo === 'fin') terminado = true;
    onEvento(tipo, payload);
  };
  for (;;) {
    const { value, done } = await lector.read();
    if (done) break;
    buf += decodificador.decode(value, { stream: true });
    for (;;) {
      const m = /\r?\n\r?\n/.exec(buf);
      if (!m) break;
      const bloque = buf.slice(0, m.index);
      buf = buf.slice(m.index + m[0].length);
      procesar(bloque);
    }
  }
  buf += decodificador.decode();
  if (buf.trim()) procesar(buf);
  return terminado ? 'fin' : 'cortado';
}
