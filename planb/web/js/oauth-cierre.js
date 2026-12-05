// Página que recibe la redirección de un servicio (OAuth). Va como archivo aparte porque la CSP
// no admite scripts en línea. Quita de la barra de direcciones lo que trajo la redirección y,
// si la conexión salió bien, cierra esta pestaña (solo puede si la abrió Plan B).
(function () {
  try {
    history.replaceState(null, '', location.pathname);
  } catch (e) { /* sin historial: no pasa nada */ }
  if (!document.body || document.body.dataset.oauth !== 'ok') return;
  var aviso = document.getElementById('oauth-cierre');
  if (aviso) aviso.hidden = false;
  setTimeout(function () {
    window.close();
  }, 4000);
})();
