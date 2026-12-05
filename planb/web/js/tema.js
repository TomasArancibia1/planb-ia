// Se carga antes del CSS pintado para que el tema guardado no parpadee.
// Solo guarda la preferencia visual (auto, claro u oscuro); nunca claves ni tokens.
(function () {
  function aplicar(tema) {
    var raiz = document.documentElement;
    if (tema === 'claro') raiz.setAttribute('data-theme', 'light');
    else if (tema === 'oscuro') raiz.setAttribute('data-theme', 'dark');
    else raiz.removeAttribute('data-theme');
    try {
      localStorage.setItem('planb.tema', JSON.stringify(tema || 'auto'));
    } catch (e) { /* almacenamiento bloqueado */ }
  }
  var guardado = 'auto';
  try {
    var v = localStorage.getItem('planb.tema');
    if (v) guardado = JSON.parse(v);
  } catch (e) { /* sin preferencia guardada */ }
  window.PlanBTema = { aplicar: aplicar };
  aplicar(guardado);
})();
