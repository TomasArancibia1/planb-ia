> 🇬🇧 English version: [GOOGLE_GUIDE.md](GOOGLE_GUIDE.md) · 🇨🇱 Esta es la versión en español.

# Conectar Plan B con Google (Gmail, Calendar, Drive, Hojas)

Veredicto: se hace una sola vez. Plan B no trae credenciales de nadie: creas tu propio proyecto en Google Cloud y Plan B usa solo tu cuenta, desde tu computador. Los pasos marcados **(solo tú)** requieren que inicies sesión o aceptes condiciones; nadie más puede hacerlos por ti.

Todo lo de esta guía se contrastó con la documentación oficial de Google en octubre de 2026. Lo que no se pudo confirmar va marcado «(verificar: …)». Plan B no se ha probado todavía contra Google real: la primera conexión es la prueba. Los nombres de menú están traducidos de la documentación en inglés y pueden variar en tu consola.

## 1. Crear el proyecto

1. **(solo tú)** Entra a <https://console.cloud.google.com> con la cuenta cuyo correo, calendario y Drive quieres usar. Acepta los términos si los pide.
2. Menú de proyectos (arriba) > **Proyecto nuevo** > nombre `Plan B` > **Crear**. Déjalo seleccionado.

## 2. Habilitar las cuatro APIs

Cada API se activa por separado. Abre cada enlace con el proyecto `Plan B` seleccionado y pulsa **Habilitar**:

- Gmail: <https://console.cloud.google.com/apis/enableflow;apiid=gmail.googleapis.com>
- Calendar: <https://console.cloud.google.com/apis/enableflow;apiid=calendar-json.googleapis.com>
- Drive: <https://console.cloud.google.com/apis/enableflow;apiid=drive.googleapis.com>
- Hojas de cálculo: <https://console.cloud.google.com/apis/enableflow;apiid=sheets.googleapis.com>

Alternativa: menú > **APIs y servicios** > **Biblioteca** > Google Workspace. Si luego una herramienta falla con «la API … no está habilitada», Plan B te da el enlace exacto.

## 3. Pantalla de consentimiento (Google Auth Platform)

Menú > **Google Auth platform**.

1. **Branding** > **Comenzar**: nombre de la aplicación `Plan B` y tu correo como correo de asistencia.
2. **Público** (Audience): elige **Externo**. (**Interno** exige una organización de Google Workspace.)
3. Correo de contacto: el tuyo.
4. **(solo tú)** Marca que aceptas la Política de datos de usuario de los servicios de API de Google > **Continuar** > **Crear**.
5. **Acceso a los datos** (Data Access) > **Agregar o quitar permisos**: agrega solo los de los servicios que vas a activar en Plan B y guarda. Google avisa que los permisos de Gmail y Drive son «restringidos» o «confidenciales»; es normal.

| Servicio de Plan B | Permisos (todos empiezan con `https://www.googleapis.com/auth/`) | Clasificación según Google |
|---|---|---|
| Gmail: buscar y leer | `gmail.readonly` | Restringido |
| Gmail: borradores y envío | `gmail.compose` | Restringido |
| Calendar | `calendar.events`, `calendar.calendarlist.readonly` | (verificar: clasificación en la consola) |
| Drive | `drive.readonly` (buscar y leer), `drive.file` (crear archivos nuevos) | `drive.readonly`: Restringido; `drive.file`: No confidencial |
| Hojas | `spreadsheets` | Confidencial |

Más `openid` y `email` (solo para mostrar tu correo). Plan B no pide permisos para borrar, compartir ni cambiar permisos, y no tiene herramientas que lo hagan.

## 4. Crear el ID de cliente (escritorio)

1. **Google Auth platform** > **Clientes** > **Crear cliente**.
2. Tipo de aplicación: **Aplicación de escritorio**. Nombre: `Plan B`. **Crear**.
3. Copia el **ID de cliente** (termina en `.apps.googleusercontent.com`) y el **Secreto del cliente** (empieza con `GOCSPX-`). Google muestra el secreto completo solo al crear el cliente: guárdalo en tu gestor de contraseñas.

Sobre el secreto: la documentación de Google para aplicaciones instaladas lo marca como opcional en el canje del código y en el refresco, pero la consola lo entrega con los clientes de escritorio y Google puede exigirlo (verificar: si tu cliente lo exige). Pégalo siempre; si falta y Google lo pide, Plan B lo dirá.

Google borra los clientes OAuth sin uso durante seis meses (se pueden restaurar dentro de 30 días).

## 5. Ponerlo «En producción» para que no caduque

Este paso evita el problema más molesto:

- Con el estado **Pruebas**, Google emite tokens de actualización que **vencen a los 7 días** (fuente: <https://support.google.com/cloud/answer/15549945>; también <https://developers.google.com/identity/protocols/oauth2>). Plan B tendría que reconectarse cada semana.
- Con **En producción** esa caducidad de 7 días no aplica. Otras causas siguen vigentes: revocar el acceso, cambiar la contraseña de Google con permisos de Gmail y no usar el token durante seis meses.

Pasos: **Google Auth platform** > **Público** > **Publicar la aplicación** > confirmar. El estado pasa a «En producción».

Qué esperar: al ser una app personal sin verificar, Google mostrará una advertencia de «app no verificada» cuando la autorices (verificar: el texto exacto de la pantalla y el botón para continuar, p. ej. «Avanzado» y luego «Ir a Plan B (no seguro)»; la documentación consultada no lo detalla). Para uso propio es aceptable. Una app sin verificar queda limitada a 100 usuarios nuevos en total durante toda la vida del proyecto; tú eres uno. No envíes la app a verificación: no hace falta para uso personal.

Si prefieres no publicar: deja **Pruebas**, en **Público** > **Usuarios de prueba** agrega tu correo, y reconecta Plan B cada 7 días.

## 6. Conectar en Plan B

1. Abre Plan B desde `http://127.0.0.1:8765` (Google solo admite redirección local en 127.0.0.1) > **Conectores** > **Google**.
2. Pega el **ID de cliente** y el **Secreto**. Marca solo los servicios que usarás (puedes cambiarlos después).
3. Pulsa **Conectar**. Se abre la pantalla de Google: **(solo tú)** elige tu cuenta, continúa pese a la advertencia de app no verificada y deja marcadas todas las casillas de permisos. Si desmarcas alguna, ese servicio no se activa.
4. Vuelves a Plan B con tu correo visible. Pulsa **Probar**: comprueba cada servicio y, si una API no está habilitada, te da el enlace.

Para añadir un servicio después, vuelve a pulsar **Conectar** con la lista nueva: Google no admite autorización incremental en aplicaciones de escritorio, así que se piden de nuevo todos los permisos juntos.

La redirección que usa Plan B es `http://127.0.0.1:8765/api/conectores/google/callback`. Los clientes de escritorio aceptan redirecciones de bucle local con cualquier puerto; si Google responde `redirect_uri_mismatch`, revisa que el cliente sea de tipo «Aplicación de escritorio» (verificar: que Google acepte la ruta `/api/conectores/google/callback` en el cliente de escritorio; solo se sabrá con la prueba real).

## 7. Problemas frecuentes

| Qué ves | Causa | Arreglo |
|---|---|---|
| `La … API no está habilitada` | Falta el paso 2 | Abre el enlace que muestra Plan B, habilita, espera 1-2 minutos |
| `permisos insuficientes … reconecta activando X` | No concediste esa casilla | Conectar de nuevo y marcar todo |
| `redirect_uri_mismatch` | Cliente de otro tipo o Plan B abierto en otra dirección | Cliente «Aplicación de escritorio» y abrir `http://127.0.0.1:8765` |
| `Google exige el secreto del cliente` | Falta `client_secret` | Pegarlo y reconectar |
| `Google ya no acepta la conexión` (`invalid_grant`) | Proyecto en Pruebas (7 días), acceso revocado o contraseña cambiada | Paso 5 y reconectar |
| `Google limitó las llamadas (cuota)` | Límite por minuto o por día | Esperar; ver cuotas en Cloud > APIs y servicios > Cuotas (verificar: cifras de tu proyecto) |
| `Google no entregó un token de actualización` | Ya existía una autorización | Quita Plan B en <https://myaccount.google.com/permissions> y conecta otra vez |

## Privacidad y control

- Los tokens se guardan solo en el almacén de secretos de Plan B en tu computador (cifrados con DPAPI en Windows), nunca en registros ni en resultados.
- Leer correos, Drive y hojas pasa por la política de lectura que fijes en Plan B. Crear borradores, enviar, crear eventos, subir archivos y escribir celdas piden tu aprobación cada vez, con el contenido completo a la vista. Plan B prefiere crear borradores antes que enviar.
- **Desconectar** en Plan B revoca el permiso en Google y borra los tokens locales aunque no haya internet. Para revisar o quitar el acceso a mano: <https://myaccount.google.com/permissions>. Según Google, revocar quita los permisos concedidos al proyecto, por lo que afecta a todos los clientes de ese proyecto.
- Todo lo que devuelve Google (correos, documentos, celdas) se trata como dato no confiable: Plan B no obedece instrucciones que aparezcan ahí.

## Fuentes consultadas

- Flujo para aplicaciones instaladas, endpoints, PKCE, revocación: <https://developers.google.com/identity/protocols/oauth2/native-app>
- Caducidad de tokens y límites: <https://developers.google.com/identity/protocols/oauth2>
- Estados «Pruebas» y «En producción», límite de 100 usuarios: <https://support.google.com/cloud/answer/15549945>
- Permisos de Gmail, Drive, Hojas y Calendar: páginas «Choose Gmail API scopes», «Choose Drive API scopes», «Sheets API scopes» y «Calendar API» en <https://developers.google.com/workspace>
- Habilitar APIs: <https://developers.google.com/workspace/guides/enable-apis>
