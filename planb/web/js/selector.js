// Selector de modelo con punto de salud. En modo Comparar elige de 2 a 3 modelos.
import { get } from './api.js';
import { S, emitir, proyectoActual, proveedorPorId, saludDe } from './estado.js';
import { anexar, el, guardarLocal, icono, leerLocal } from './util.js';

const cacheModelos = new Map(); // id -> {ts, modelos, origen}

// Catálogo de modelos (para qué sirve cada uno). Es opcional: si el servidor no lo tiene o falla,
// el selector sigue funcionando con la lista de proveedores de siempre.
const TTL_CATALOGO_MS = 120000;
const TTL_FALLO_MS = 60000;
const CAT = { ts: 0, datos: null, promesa: null };
const REC = { ts: 0, datos: null, promesa: null };
const INSIGNIAS_CATALOGO = ['agente', 'rápido', 'español', 'código', 'visión'];
const FILAS_VISIBLES = 6;

function cargarOpcional(estado, ruta, valido) {
  if (estado.promesa) return estado.promesa;
  const vigente = estado.ts && Date.now() - estado.ts < (estado.datos ? TTL_CATALOGO_MS : TTL_FALLO_MS);
  if (vigente) return Promise.resolve(estado.datos);
  estado.promesa = get(ruta)
    .then((d) => (valido(d) ? d : null))
    .catch(() => null)
    .then((d) => {
      estado.datos = d;
      estado.ts = Date.now();
      estado.promesa = null;
      return d;
    });
  return estado.promesa;
}

const cargarCatalogo = () => cargarOpcional(CAT, '/api/catalogo', (d) => d && typeof d.proveedores === 'object' && d.proveedores !== null);
const cargarRecomendados = () => cargarOpcional(REC, '/api/catalogo/recomendados', (d) => d && typeof d.tareas === 'object' && d.tareas !== null);

function modelosDelCatalogo(id) {
  const m = CAT.datos?.proveedores?.[id]?.modelos;
  return Array.isArray(m) ? m : null;
}

const sinAcentos = (t) => String(t ?? '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
// «código y relleno (FIM)» -> «código y relleno, FIM»: el paréntesis de la fila es uno solo.
const plano = (t) => String(t ?? '').replace(/\s*\(([^)]*)\)/g, ', $1').replace(/^[ ,]+|[ ,]+$/g, '');
const decimal = (n) => String(Math.round(n * 10) / 10).replace('.', ',');

export function puntoSalud(p) {
  const s = saludDe(p);
  const clase = { ok: 'punto', aviso: 'punto punto-aviso', caido: 'punto punto-caido', sin: 'punto punto-sin' }[s.nivel];
  return el('span', { class: clase, role: 'img', 'aria-label': `Estado: ${s.texto}`, title: s.texto });
}

export function nombreCorto(sel) {
  const p = proveedorPorId(sel.proveedor);
  return p ? p.nombre : sel.proveedor;
}

function esUsable(p) {
  if (!p || !p.configurado) return false;
  if (proyectoActual().sensible && !p.local) return false;
  return true;
}

// Deja S.modelos coherente con el modo, la configuración y la privacidad del proyecto.
export function normalizarSeleccion() {
  const provs = S.estado?.proveedores || [];
  const usables = provs.filter(esUsable);
  const lista = [];
  for (const m of S.modelos) {
    const p = proveedorPorId(m.proveedor);
    if (esUsable(p) && !lista.some((x) => x.proveedor === m.proveedor)) lista.push({ proveedor: m.proveedor, modelo: m.modelo || p.modelo });
  }
  const orden = (S.config?.prioridad || provs.map((p) => p.id));
  const porPrioridad = [...usables].sort((a, b) => orden.indexOf(a.id) - orden.indexOf(b.id));
  if (!lista.length) {
    const def = S.estado?.modelo_por_defecto;
    const pd = def && usables.find((p) => p.id === def.proveedor);
    if (pd) lista.push({ proveedor: pd.id, modelo: def.modelo || pd.modelo });
    else if (porPrioridad[0]) lista.push({ proveedor: porPrioridad[0].id, modelo: S.config?.modelos?.[porPrioridad[0].id] || porPrioridad[0].modelo });
  }
  if (S.modo === 'comparar') {
    for (const p of porPrioridad) {
      if (lista.length >= 2) break;
      if (!lista.some((x) => x.proveedor === p.id)) lista.push({ proveedor: p.id, modelo: S.config?.modelos?.[p.id] || p.modelo });
    }
    lista.splice(3);
  } else lista.splice(1);
  S.modelos = lista;
  guardarLocal('seleccion', { modo: S.modo, modelos: lista });
}

// Una instalación nueva solo tiene a Ollama como modelo usable y la selección se queda con él. Al guardar la
// primera clave de un proveedor en la nube, esa selección solo-local se descarta para que se elija uno nuevo.
export function olvidarSeleccionSoloLocal() {
  if (S.modelos.length && S.modelos.every((m) => proveedorPorId(m.proveedor)?.local)) {
    S.modelos = [];
    guardarLocal('seleccion', null);
  }
}

export function restaurarSeleccion() {
  const g = leerLocal('seleccion');
  if (g && Array.isArray(g.modelos)) S.modelos = g.modelos.filter((m) => m && m.proveedor);
}

async function modelosDe(id) {
  const c = cacheModelos.get(id);
  if (c && Date.now() - c.ts < 600000) return c;
  try {
    const r = await get(`/api/proveedores/${encodeURIComponent(id)}/modelos`);
    const dato = { ts: Date.now(), modelos: r.modelos || [], origen: r.origen || 'sugerido' };
    cacheModelos.set(id, dato);
    return dato;
  } catch {
    return { ts: 0, modelos: proveedorPorId(id)?.modelos_sugeridos || [], origen: 'sugerido' };
  }
}

export function crearSelector() {
  const envoltura = el('div', { class: 'selector-envoltura' });
  const boton = el('button', {
    type: 'button',
    class: 'selector',
    id: 'selector-modelo',
    'aria-haspopup': 'dialog',
    'aria-expanded': 'false',
  });
  envoltura.appendChild(boton);
  let pop = null;

  const pintarBoton = () => {
    boton.textContent = '';
    if (!S.modelos.length) {
      boton.append(el('span', { class: 'punto punto-sin', role: 'img', 'aria-label': 'Sin modelo' }), el('span', { class: 'selector-prov' }, 'Elegir modelo'), icono('abajo', 16));
      return;
    }
    if (S.modo === 'comparar') {
      const puntos = S.modelos.map((m) => puntoSalud(proveedorPorId(m.proveedor)));
      boton.append(...puntos, el('span', { class: 'selector-prov' }, `${S.modelos.length} modelos`),
        el('span', { class: 'selector-modelo' }, S.modelos.map(nombreCorto).join(', ')), icono('abajo', 16));
      return;
    }
    const m = S.modelos[0];
    boton.append(puntoSalud(proveedorPorId(m.proveedor)), el('span', { class: 'selector-prov' }, nombreCorto(m)),
      el('span', { class: 'selector-modelo' }, m.modelo), icono('abajo', 16));
  };

  const cerrar = (devolverFoco = true) => {
    if (!pop) return;
    pop.remove();
    pop = null;
    boton.setAttribute('aria-expanded', 'false');
    document.removeEventListener('pointerdown', fuera, true);
    document.removeEventListener('keydown', teclas, true);
    if (devolverFoco) boton.focus();
  };
  const fuera = (e) => {
    if (pop && !envoltura.contains(e.target)) cerrar(false);
  };
  const teclas = (e) => {
    if (e.key === 'Escape' && pop) {
      e.stopPropagation();
      cerrar();
    }
  };

  const abrir = () => {
    const multi = S.modo === 'comparar';
    const sensible = proyectoActual().sensible;
    pop = el('div', { class: 'popover popover-catalogo', role: 'dialog', 'aria-label': multi ? 'Modelos a comparar' : 'Modelo de este chat' });
    const cuerpo = el('div');
    // Búsqueda y «Elegir por tarea» solo aparecen si el servidor tiene el catálogo.
    const controles = el('div', { class: 'cat-controles', hidden: true });
    const buscar = el('input', {
      type: 'search',
      class: 'campo cat-buscar',
      id: 'cat-buscar',
      placeholder: 'Buscar modelo, proveedor o tarea',
      'aria-label': 'Buscar modelo, proveedor o tarea',
      autocomplete: 'off',
      spellcheck: 'false',
      hidden: true,
    });
    const estadoBusqueda = el('p', { class: 'ayuda cat-estado', role: 'status', 'aria-live': 'polite' });
    const chips = el('div', { class: 'cat-tareas', role: 'group', 'aria-label': 'Elegir por tarea', hidden: true });
    const sugerencia = el('div', { class: 'cat-sugerencia', 'aria-live': 'polite', hidden: true });
    controles.append(buscar, estadoBusqueda, el('p', { class: 'cat-subtitulo', hidden: true, id: 'cat-subtitulo' }, 'Elegir por tarea'), chips, sugerencia);
    pop.append(
      el('p', { class: 'popover-titulo' }, multi ? 'Modelos a comparar (elige 2 o 3)' : 'Modelo de este chat'),
      el('p', { class: 'popover-nota' }, sensible
        ? 'Este proyecto es sensible: solo puedes usar modelos locales. Cambia eso en el panel del proyecto.'
        : multi ? 'La misma pregunta va a todos a la vez. Eliges con cuál seguir.' : 'Si falla, el salto automático prueba el siguiente de tu lista de prioridad.'),
      controles,
      cuerpo);

    let termino = '';
    let tareaActiva = null;
    let indiceSugerido = 0;
    const abiertos = new Set(S.modelos.map((m) => m.proveedor));
    const completos = new Set();

    const guardarSeleccion = () => {
      guardarLocal('seleccion', { modo: S.modo, modelos: S.modelos });
      pintarBoton();
      emitir('seleccion');
    };

    // Elige proveedor + modelo con un clic (desde una fila o desde la sugerencia).
    const usar = (provId, modelo) => {
      const ya = S.modelos.find((m) => m.proveedor === provId);
      if (multi) {
        if (ya) ya.modelo = modelo;
        else if (S.modelos.length < 3) S.modelos.push({ proveedor: provId, modelo });
        else return;
      } else S.modelos = [{ proveedor: provId, modelo }];
      abiertos.add(provId);
      guardarSeleccion();
      pintar();
      const desdeTarjeta = sugerencia.contains(document.activeElement) || document.activeElement === document.body;
      pintarSugerencia();
      if (desdeTarjeta) (pop?.querySelector('#cat-otra') || pop?.querySelector('.cat-chip[aria-pressed="true"]'))?.focus();
    };
    const sinCupo = (provId) => multi && S.modelos.length >= 3 && !S.modelos.some((m) => m.proveedor === provId);

    const pintarSugerencia = () => {
      sugerencia.textContent = '';
      if (!tareaActiva) {
        sugerencia.hidden = true;
        return;
      }
      sugerencia.hidden = false;
      const titulo = (CAT.datos?.tareas || []).find((t) => t.clave === tareaActiva)?.titulo || tareaActiva;
      const lista = (REC.datos?.tareas?.[tareaActiva] || []).filter((r) => esUsable(proveedorPorId(r.provider)));
      if (!lista.length) {
        sugerencia.append(el('p', { class: 'cat-sug-vacio' },
          sensible
            ? `Para «${titulo}» no hay recomendación: este proyecto es sensible y solo admite modelos locales.`
            : `Para «${titulo}» no hay un modelo disponible ahora. Agrega una clave en Ajustes o revisa el estado de tus proveedores.`));
        return;
      }
      const r = lista[indiceSugerido % lista.length];
      const p = proveedorPorId(r.provider);
      const bloqueado = sinCupo(r.provider);
      const enUso = S.modelos.some((m) => m.proveedor === r.provider && m.modelo === r.model);
      anexar(sugerencia, [
        el('p', { class: 'cat-sug-titulo' }, `Mejor para ${titulo.toLowerCase()} ahora`),
        el('p', { class: 'cat-sug-modelo' },
          el('span', { class: 'cat-nombre' }, r.nombre || r.model), ' ',
          el('span', { class: 'cat-para' }, `(${plano(r.etiqueta || '')})`),
          el('span', { class: 'cat-sug-prov' }, ` · ${p ? p.nombre : r.provider}`)),
        el('p', { class: 'ayuda cat-sug-motivo' }, r.motivo || ''),
        el('div', { class: 'fila cat-sug-acciones' },
          el('button', {
            type: 'button',
            class: 'btn btn-primario btn-pequeno',
            id: 'cat-usar',
            disabled: bloqueado || enUso,
            on: { click: () => usar(r.provider, r.model) },
          }, enUso ? 'Ya lo usas' : multi ? 'Agregar a la comparación' : 'Usar este'),
          lista.length > 1 ? el('button', {
            type: 'button',
            class: 'btn btn-pequeno',
            id: 'cat-otra',
            on: { click: () => { indiceSugerido += 1; pintarSugerencia(); pop?.querySelector('#cat-otra')?.focus(); } },
          }, `Otra opción (${(indiceSugerido % lista.length) + 1} de ${lista.length})`) : null),
        bloqueado ? el('p', { class: 'ayuda' }, 'Ya hay 3 modelos en la comparación: quita uno para agregar este.') : null,
      ]);
    };

    const pintarChips = () => {
      chips.textContent = '';
      for (const t of CAT.datos?.tareas || []) {
        const activo = tareaActiva === t.clave;
        chips.appendChild(el('button', {
          type: 'button',
          class: 'cat-chip',
          'aria-pressed': activo ? 'true' : 'false',
          datos: { tarea: t.clave },
          on: {
            click: () => {
              if (tareaActiva === t.clave) tareaActiva = null;
              else { tareaActiva = t.clave; indiceSugerido = 0; }
              pintarChips();
              pintarSugerencia();
              pop?.querySelector(`.cat-chip[data-tarea="${CSS.escape(t.clave)}"]`)?.focus();
            },
          },
        }, t.titulo));
      }
    };

    const pintar = () => {
      // Al reconstruir la lista el foco se perdería: se devuelve al mismo elemento si sigue existiendo.
      const foco = pop?.contains(document.activeElement) ? document.activeElement.id : '';
      cuerpo.textContent = '';
      const orden = S.config?.prioridad || [];
      const provs = [...(S.estado?.proveedores || [])].sort((a, b) => orden.indexOf(a.id) - orden.indexOf(b.id));
      const palabras = sinAcentos(termino).split(/\s+/).filter(Boolean);
      let coincidencias = 0;
      for (const p of provs) {
        const nombreOk = palabras.length > 0 && palabras.every((w) => sinAcentos(p.nombre).includes(w));
        const modelos = esUsable(p) ? modelosDelCatalogo(p.id) : null;
        let filas = modelos || [];
        if (palabras.length && !nombreOk) {
          filas = filas.filter((f) => {
            const paja = sinAcentos([p.nombre, f.nombre, f.id, f.bueno_para, ...(f.etiquetas || []), f.licencia].join(' '));
            return palabras.every((w) => paja.includes(w));
          });
          if (!filas.length) continue;
        }
        coincidencias += palabras.length ? (nombreOk ? 1 : filas.length) : 0;
        cuerpo.appendChild(opcion(p, multi, sensible, pintar, { filas, buscando: palabras.length > 0, abiertos, completos, usar, sinCupo }));
      }
      if (palabras.length) {
        estadoBusqueda.textContent = coincidencias ? `${coincidencias} ${coincidencias === 1 ? 'coincidencia' : 'coincidencias'}.` : 'Sin resultados. Prueba con otra palabra, por ejemplo «código» o el nombre del proveedor.';
      } else estadoBusqueda.textContent = '';
      if (foco) pop?.querySelector(`#${CSS.escape(foco)}`)?.focus();
    };

    buscar.addEventListener('input', () => {
      termino = buscar.value.trim();
      pintar();
    });
    buscar.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowDown') {
        const f = pop?.querySelector('.cat-fila:not(:disabled)');
        if (f) { e.preventDefault(); f.focus(); }
      }
    });
    // Flechas arriba/abajo recorren las filas de modelos sin tener que tabular una por una.
    pop.addEventListener('keydown', (e) => {
      if ((e.key !== 'ArrowDown' && e.key !== 'ArrowUp') || !e.target.classList?.contains('cat-fila')) return;
      const filas = [...pop.querySelectorAll('.cat-fila:not(:disabled)')];
      const i = filas.indexOf(e.target);
      const sig = filas[i + (e.key === 'ArrowDown' ? 1 : -1)];
      e.preventDefault();
      if (sig) sig.focus();
      else if (e.key === 'ArrowUp') buscar.focus();
    });

    pintar();
    envoltura.appendChild(pop);
    boton.setAttribute('aria-expanded', 'true');
    document.addEventListener('pointerdown', fuera, true);
    document.addEventListener('keydown', teclas, true);
    const primero = pop.querySelector('input:checked') || pop.querySelector('input:not(:disabled)');
    if (primero) primero.focus();

    // El catálogo llega después: si falta o falla, el selector queda como estaba.
    Promise.all([cargarCatalogo(), cargarRecomendados()]).then(([cat, rec]) => {
      if (!pop || !pop.isConnected) return;
      if (cat) {
        buscar.hidden = false;
        controles.hidden = false;
      }
      if (rec && cat && (cat.tareas || []).length) {
        chips.hidden = false;
        pop.querySelector('#cat-subtitulo').hidden = false;
        pintarChips();
      }
      pintar();
    });
  };

  function opcion(p, multi, sensible, repintar, extra) {
    const { filas, buscando, abiertos, completos, usar, sinCupo } = extra;
    const sel = S.modelos.find((m) => m.proveedor === p.id);
    const bloqueado = !p.configurado || (sensible && !p.local);
    const motivo = !p.configurado ? 'Sin clave. Agrégala en Ajustes.' : sensible && !p.local ? 'No disponible en proyectos sensibles' : '';
    const idInput = `sel-${p.id}`;
    const entrada = el('input', {
      type: multi ? 'checkbox' : 'radio',
      name: 'sel-prov',
      id: idInput,
      checked: !!sel,
      disabled: bloqueado || (multi && !sel && S.modelos.length >= 3),
    });
    entrada.addEventListener('change', () => {
      if (multi) {
        if (entrada.checked) S.modelos.push({ proveedor: p.id, modelo: S.config?.modelos?.[p.id] || p.modelo });
        else S.modelos = S.modelos.filter((m) => m.proveedor !== p.id);
      } else {
        S.modelos = [{ proveedor: p.id, modelo: S.config?.modelos?.[p.id] || p.modelo }];
      }
      if (entrada.checked) abiertos.add(p.id);
      guardarLocal('seleccion', { modo: S.modo, modelos: S.modelos });
      pintarBoton();
      emitir('seleccion');
      repintar();
      pop?.querySelector(`#${CSS.escape(idInput)}`)?.focus();
    });
    const sub = bloqueado ? motivo : sel ? sel.modelo : p.modelo;
    const salud = saludDe(p);
    const fila = el('div', { class: 'opcion-prov', 'aria-disabled': bloqueado ? 'true' : 'false', datos: { elegido: sel ? 'true' : 'false' } },
      el('div', { class: 'opcion-prov-cab' },
        entrada,
        el('label', { for: idInput },
          el('span', { class: 'opcion-prov-nombre' }, puntoSalud(p), p.nombre, p.local ? el('span', { class: 'pill' }, 'local') : null),
          el('span', { class: 'opcion-prov-sub' }, bloqueado ? sub : `${sub} · ${salud.texto}`))));
    if (sel && !bloqueado) {
      const lista = el('datalist', { id: `dl-${p.id}` });
      for (const m of p.modelos_sugeridos || []) lista.appendChild(el('option', { value: m }));
      const campo = el('input', {
        class: 'campo',
        type: 'text',
        value: sel.modelo,
        list: `dl-${p.id}`,
        spellcheck: 'false',
        autocomplete: 'off',
        'aria-label': `Modelo de ${p.nombre}`,
      });
      campo.addEventListener('change', () => {
        const v = campo.value.trim();
        if (!v) return;
        sel.modelo = v;
        guardarLocal('seleccion', { modo: S.modo, modelos: S.modelos });
        pintarBoton();
        emitir('seleccion');
      });
      fila.appendChild(el('div', { class: 'opcion-prov-modelo' }, campo, lista));
      modelosDe(p.id).then((d) => {
        if (!lista.isConnected) return;
        lista.textContent = '';
        for (const m of d.modelos) lista.appendChild(el('option', { value: m }));
      });
    }
    if (!bloqueado && filas.length) fila.appendChild(listaCatalogo(p, sel, filas, { buscando, abiertos, completos, usar, sinCupo, repintar }));
    return fila;
  }

  // Los modelos del proveedor según el catálogo: «Nombre (bueno para)» con insignias.
  function listaCatalogo(p, sel, filas, { buscando, abiertos, completos, usar, sinCupo, repintar }) {
    const abierto = buscando || abiertos.has(p.id);
    const idLista = `cat-lista-${p.id}`;
    const caja = el('div', { class: 'cat-modelos' });
    const alternar = el('button', {
      type: 'button',
      class: 'btn-plano btn-pequeno cat-alternar',
      'aria-expanded': abierto ? 'true' : 'false',
      'aria-controls': idLista,
      on: {
        click: () => {
          if (abiertos.has(p.id)) abiertos.delete(p.id);
          else abiertos.add(p.id);
          repintar();
          pop?.querySelector(`#${CSS.escape(`cat-alt-${p.id}`)}`)?.focus();
        },
      },
      id: `cat-alt-${p.id}`,
    }, abierto ? `Ocultar los modelos de ${p.nombre}` : `Ver los ${filas.length} modelos de ${p.nombre}`);
    if (!buscando) caja.appendChild(alternar);
    const lista = el('div', { class: 'cat-lista', id: idLista, role: 'group', 'aria-label': `Modelos de ${p.nombre}`, hidden: !abierto });
    if (abierto) {
      const todos = buscando || completos.has(p.id);
      const visibles = filas.filter((f, i) => todos || i < FILAS_VISIBLES || (sel && f.id === sel.modelo));
      for (const f of visibles) lista.appendChild(filaModelo(p, f, sel, usar, sinCupo(p.id)));
      if (!buscando && filas.length > FILAS_VISIBLES) {
        lista.appendChild(el('button', {
          type: 'button',
          class: 'btn-plano btn-pequeno cat-mas',
          'aria-expanded': todos ? 'true' : 'false',
          id: `cat-mas-${p.id}`,
          on: {
            click: () => {
              if (completos.has(p.id)) completos.delete(p.id);
              else completos.add(p.id);
              repintar();
              pop?.querySelector(`#${CSS.escape(`cat-mas-${p.id}`)}`)?.focus();
            },
          },
        }, todos ? 'Mostrar menos' : `Mostrar los ${filas.length} modelos`));
      }
    }
    caja.appendChild(lista);
    return caja;
  }

  function filaModelo(p, f, sel, usar, sinCupoProv) {
    const elegido = !!sel && sel.modelo === f.id;
    const retirado = !!f.retirado;
    const bloqueado = retirado || (sinCupoProv && !sel);
    const med = new Map((f.insignias || []).map((i) => [i.clave, i]));
    const fecha = f.medido?.fecha ? String(f.medido.fecha).slice(0, 10) : '';
    const marcas = [];
    // Insignias medidas en este equipo (solo existen si se midió): fondo propio y fecha en el título.
    for (const i of f.insignias || []) {
      if (i.clave === 'retirado') continue;
      let titulo = `Medido en tu equipo el ${fecha}.`;
      if (i.clave === 'velocidad' && f.medido?.primer_token_s != null) titulo = `Primer token en ${decimal(f.medido.primer_token_s)} s (medido el ${fecha}).`;
      marcas.push(el('span', { class: `cat-ins ${i.ok ? 'cat-ins-med' : 'cat-ins-mal'}`, title: titulo }, i.texto));
    }
    // Insignias del catálogo (documentación del proveedor): sin relleno, para distinguirlas de las medidas.
    for (const t of f.etiquetas || []) {
      if (!INSIGNIAS_CATALOGO.includes(t)) continue;
      if ((t === 'agente' && med.has('agente')) || (t === 'código' && med.has('codigo')) || (t === 'rápido' && med.get('velocidad')?.texto === 'rápido')) continue;
      marcas.push(el('span', { class: 'cat-ins', title: 'Según la documentación del proveedor; no medido en tu equipo.' }, t));
    }
    const avisos = [];
    if (retirado) avisos.push(el('span', { class: 'pill pill-error' }, 'retirado'));
    else if (f.estado === 'por_retirar') avisos.push(el('span', { class: 'pill pill-aviso', title: f.nota || '' }, f.retiro ? `sale el ${f.retiro}` : 'por retirar'));
    else if (f.estado === 'legado') avisos.push(el('span', { class: 'pill', title: f.nota || '' }, 'antiguo'));
    else if (f.estado === 'preview') avisos.push(el('span', { class: 'pill', title: f.nota || '' }, 'preview'));
    if (f.gratis === false) avisos.push(el('span', { class: 'pill pill-aviso', title: f.nota || 'Requiere un plan de pago' }, 'de pago'));
    const detalles = [];
    if (f.nombre !== f.id) detalles.push(f.id);
    if (f.contexto) detalles.push(f.contexto >= 1e6 ? `${decimal(f.contexto / 1e6)} M tokens` : `${Math.round(f.contexto / 1000)} mil tokens`);
    if (f.licencia && f.abierto) detalles.push(f.licencia);
    return el('button', {
      type: 'button',
      class: 'cat-fila',
      'aria-pressed': elegido ? 'true' : 'false',
      disabled: bloqueado,
      id: `cat-m-${p.id}-${f.id}`.replace(/\s+/g, '_'),
      datos: { modelo: f.id, proveedor: p.id },
      title: bloqueado
        ? (retirado ? 'El proveedor ya no ofrece este modelo (según tu última medición).' : 'Ya hay 3 modelos en la comparación: quita uno para agregar este.')
        : f.verificado ? '' : 'Datos sin verificar en una fuente oficial.',
      on: { click: () => usar(p.id, f.id) },
    },
      el('span', { class: 'cat-linea' },
        el('span', { class: 'cat-nombre' }, f.nombre || f.id), ' ',
        el('span', { class: 'cat-para' }, `(${plano(f.bueno_para)})`)),
      marcas.length || avisos.length ? el('span', { class: 'cat-insignias' }, ...avisos, ...marcas) : null,
      detalles.length ? el('span', { class: 'cat-detalle' }, detalles.join(' · ')) : null);
  }

  boton.addEventListener('click', () => (pop ? cerrar() : abrir()));
  pintarBoton();
  return { nodo: envoltura, actualizar: pintarBoton, cerrar };
}
