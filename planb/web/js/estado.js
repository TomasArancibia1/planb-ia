// Estado compartido de la interfaz. Los módulos lo leen y avisan los cambios por el bus.

import { cargarEstado } from './api.js';

export const S = {
  estado: null,
  config: null,
  proyectos: [],
  chatsPorProyecto: {},
  proyectoId: 'general',
  chatId: null,
  chat: null,
  vista: 'chat', // chat | proyecto | ajustes | conectores
  modo: 'chat', // chat | agente | comparar
  modelos: [], // [{proveedor, modelo}]; uno en chat/agente, de 2 a 3 en comparar
  salto: true,
  adjuntos: [],
  turnos: new Map(), // chatId -> turno en curso
  pruebas: {}, // proveedor -> último resultado de /api/salud
  expandidos: new Set(['general']),
};

const bus = new EventTarget();
export const emitir = (nombre, detalle) => bus.dispatchEvent(new CustomEvent(nombre, { detail: detalle }));
export const escuchar = (nombre, fn) => bus.addEventListener(nombre, (e) => fn(e.detail));

export function proveedorPorId(id) {
  return (S.estado?.proveedores || []).find((p) => p.id === id) || null;
}

export function proyectoActual() {
  return S.proyectos.find((p) => p.id === S.proyectoId) || { id: 'general', nombre: 'General', sensible: false };
}

export function nombreProveedor(id) {
  return proveedorPorId(id)?.nombre || id || 'Modelo';
}

// Nivel de salud de un proveedor, con texto para que no dependa solo del color.
export function saludDe(p) {
  if (!p) return { nivel: 'sin', texto: 'Sin información' };
  if (!p.configurado) return { nivel: 'sin', texto: 'Sin clave configurada' };
  const prueba = S.pruebas[p.id];
  if (prueba && Date.now() - prueba.ts < 120000) {
    if (!prueba.ok) return { nivel: 'caido', texto: `Falló la última prueba: ${prueba.detalle || 'sin detalle'}` };
    return { nivel: 'ok', texto: `Respondió en ${String(prueba.segundos).replace('.', ',')} s` };
  }
  const s = p.salud || {};
  const hasta = s.en_enfriamiento_hasta ? new Date(s.en_enfriamiento_hasta) : null;
  if (hasta && hasta.getTime() > Date.now()) {
    const hh = hasta.toLocaleTimeString('es-CL', { hour: '2-digit', minute: '2-digit' });
    return { nivel: 'caido', texto: `En pausa por fallos seguidos hasta las ${hh}` };
  }
  if ((s.fallos_seguidos || 0) >= 3) return { nivel: 'caido', texto: `${s.fallos_seguidos} fallos seguidos` };
  if ((s.fallos_seguidos || 0) > 0) return { nivel: 'aviso', texto: 'La última llamada falló' };
  if (s.latencia_mediana_s && s.latencia_mediana_s > 12) {
    return { nivel: 'aviso', texto: `Lento: mediana de ${String(s.latencia_mediana_s).replace('.', ',')} s` };
  }
  if (s.ok_recientes) return { nivel: 'ok', texto: `${s.ok_recientes} llamadas recientes sin fallas` };
  return { nivel: 'ok', texto: 'Sin fallas registradas' };
}

// Acciones de navegación; las asigna app.js para que los módulos no se importen en círculo.
export const nav = {};

export async function refrescarEstado() {
  try {
    S.estado = await cargarEstado();
    emitir('estado-cambio');
  } catch {
    /* api.js ya avisó del problema de conexión o de sesión */
  }
}
