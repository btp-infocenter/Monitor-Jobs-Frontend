# Monitor de jobs SAP

Aplicación de Streamlit para ver los jobs de fondo (SM37) de cada cliente y
ambiente. Consulta el servicio OData V4 `ZSD_JOB_MONITOR` del sistema SAP:

```text
/sap/opu/odata4/sap/z_api_job_monitor_o4/srvd_a2x/sap/zsd_job_monitor/0001/JobMonitor
```

Usa la misma arquitectura y el mismo tema (SAP Fiori Evening Horizon, tipografía
72) que el Monitor de SAP CPI.

## Instalación y arranque local

Usá Python 3.11 o posterior. Desde la carpeta del proyecto, ejecutá:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
mkdir -p .streamlit
cp -n secrets.example.toml .streamlit/secrets.toml
python -m streamlit run app.py
```

Completá `.streamlit/secrets.toml` con los datos del sistema:

| Campo | Valor |
| --- | --- |
| `name`, `environment` | Nombre visible del cliente y ambiente, por ejemplo `Semcor S.A.` y `DEV`. |
| `url` | Protocolo, host y puerto del sistema, sin la ruta del servicio. Por ejemplo `http://10.20.10.144:8000`. |
| `username`, `password` | Usuario técnico con autorización para el servicio. |
| `sap_client` | Mandante de tres dígitos. Opcional. |

Para agregar otro sistema, agregá otra sección, por ejemplo `[systems.cliente_prd]`.
Si el nombre de la sección tiene espacios o puntos, encerralo entre comillas:
`[systems."Cliente S.A. - PRD"]`.

La app se conecta directamente al host configurado. La computadora debe llegar
por red al sistema, por ejemplo desde la red de la empresa o por VPN. Un dev
space de BAS no llega a la red interna: en ese caso, desplegá en Cloud Foundry,
que accede al sistema por el Cloud Connector.

`.streamlit/secrets.toml` contiene credenciales y está excluido de Git.

## Uso

Elegí **Cliente y ambiente** y el **Período**, escribí el **Nombre del job** y,
si querés, elegí uno o más estados en **Estado en SAP**. Pulsá **Ir**.
Estos filtros se envían a SAP en el `$filter` de OData. Por ejemplo, el estado
**Activo** y el job `ZTEST_JOB_ACTIVO` generan:

```text
$filter=JobName eq 'ZTEST_JOB_ACTIVO' and JobStatus eq 'R'
```

El **Nombre del job** es obligatorio y se pasa a mayúsculas, como lo guarda SAP.
Admite `*` como comodín, pero no un nombre formado solo por comodines:

| Nombre | Jobs que trae | Filtro OData |
| --- | --- | --- |
| `ZTEST_JOB_ACTIVO` | Ese nombre exacto | `JobName eq 'ZTEST_JOB_ACTIVO'` |
| `Z*` | Los que empiezan con `Z` | `startswith(JobName,'Z')` |
| `*ACTIVO` | Los que terminan en `ACTIVO` | `endswith(JobName,'ACTIVO')` |
| `*TEST*` | Los que contienen `TEST` | `contains(JobName,'TEST')` |

Con varios estados, la app los une con `or`, porque el servicio no admite `in`:

```text
$filter=startswith(JobName,'Z') and (JobStatus eq 'F' or JobStatus eq 'A')
```

El período filtra por **fecha de inicio** del job (`StartDate`), en el
calendario del sistema SAP: **Hoy**, **Ayer**, **Últimos 7 días**,
**Últimos 30 días**, **Rango de fechas** o **Todas las fechas**. Los jobs
planificados o liberados que todavía no empezaron no tienen fecha de inicio,
así que solo aparecen con **Todas las fechas**. Un job activo que empezó ayer
aparece en **Ayer**.

**Cantidad de jobs** limita la consulta a los jobs más recientes por fecha y
hora de inicio: **Últimos 10** (por defecto), 25, 50, 100, 500, 1000 o **Todos**.
La app envía `$top` y `$orderby=StartDate desc,StartTime desc`, así SAP devuelve
solo esos jobs. Bajo la consulta se muestra cuántos jobs cumplen los filtros en
SAP, por ejemplo `Jobs cargados: 10 de 14682, los más recientes`. **Todos** puede
tardar mucho en sistemas con miles de jobs.

La pantalla sigue el patrón de un List Report de Fiori: cabecera con la barra de
filtros y el botón **Ir**, y debajo la tabla **Jobs** con la cantidad de jobs
cargados. Todos los filtros están en la barra de filtros y se aplican en SAP al
pulsar **Ir**. En la tabla:

- Cada fila muestra el nombre del job con su número (`JobCount`) debajo.
- Un clic en la cabecera de una columna ordena por esa columna; otro clic
  invierte el orden.
- Un clic en una fila muestra el detalle debajo de la tabla: estado, inicio,
  fin, duración, usuario y número de job. Otro clic en la misma fila lo cierra.
- **Exportar** descarga los jobs cargados en un archivo CSV que abre en Excel.

**Actualización automática** repite la consulta cada 5 segundos a 1 minuto, en pasos de 5 segundos,
después de una primera consulta. Cambiar el cliente, el período, el estado o
el nombre del job descarta los resultados y detiene las actualizaciones hasta
la próxima consulta.

### Modo oscuro y claro

El engranaje de la barra superior permite elegir el **Tema**: **Oscuro** (Evening
Horizon, por defecto) o **Claro** (Morning Horizon). Al cambiarlo, la página se
recarga y hay que volver a consultar. La elección se guarda en el navegador, así
que cada usuario conserva la suya. Los colores de cada modo están en
`[theme.dark]` y `[theme.light]` de `.streamlit/config.toml`.

### Estados

| Código | Nombre en SAP | Estado |
| --- | --- | --- |
| `P` | PRELIM | Planificado |
| `S` | SCHEDUL | Liberado |
| `Y` | READY | Listo |
| `R` | RUNNING | Activo |
| `F` | FINISHED | Finalizado |
| `A` | ABORTED | Cancelado |
| `Z` | — | Suspendido |

La columna **Estado** de la tabla muestra el estado de cada job con su nombre en
SAP, por ejemplo `Finalizado (FINISHED)`. Para ver solo algunos estados, elegilos
en **Estado en SAP** antes de consultar.

Los jobs PRELIM y SCHEDUL todavía no empezaron y no tienen fecha de inicio: para
verlos, elegí **Todas las fechas** y ese estado en **Estado en SAP**.

### Fechas y duración

`StartDate`/`StartTime` y `EndDate`/`EndTime` se interpretan en hora del sistema
SAP, configurada como `America/Asuncion` en `SAP_TIME` (`jobs.py`). `LastRefresh`
se interpreta como un timestamp UTC. En los datos de ejemplo, el inicio a las
09:11:57, `ElapsedSecs = 1` y `LastRefresh = 20261119121158` (12:11:58 UTC)
coinciden con esa interpretación. Si un sistema usa otra zona horaria, cambiá
`SAP_TIME`.

Las fechas y horas vacías se muestran como `—`. Según el sistema llegan como `--` y
`::` o con espacios, como ` - - ` y ` : : `; la app reconoce las dos formas.

Si SAP devuelve un dato de un job que no se puede interpretar (por ejemplo una
hora `24:00:00` o una duración negativa), el job igual se muestra, con ese dato
vacío, y sobre la tabla aparece un aviso con un ejemplo: el job, el campo y el
valor recibido. Si la fecha es válida y la hora no, se conserva la fecha con la
hora `00:00:00`. Solo falla la consulta entera cuando a un job le falta el nombre
o el número (`JobName`, `JobCount`); en ese caso el error indica el valor recibido.

SAP envía `ElapsedSecs` solo en los jobs activos; en los terminados llega en `0`.
Por eso la **Duración** se calcula así:

- Job con inicio y fin: fin menos inicio.
- Job activo, con la **Actualización automática** desactivada: `ElapsedSecs`, el
  valor del momento de la consulta. Queda congelado hasta consultar de nuevo.
- Job activo, con la **Actualización automática** activada: `ElapsedSecs` más el
  tiempo desde la consulta. La tabla se redibuja cada segundo y la duración
  avanza entre una consulta y la siguiente.
- Job sin fecha de inicio: `—`.

El contador de un job activo se muestra en amarillo desde los 30 segundos y en
rojo desde 1 minuto (`DURATION_YELLOW_SECS` y `DURATION_RED_SECS` en `app.py`).

### Errores

Si SAP rechaza la consulta, la app muestra el código HTTP y el mensaje de SAP:

- **HTTP 400:** el servicio no admite algún filtro. Revisá el mensaje de SAP.
- **HTTP 401:** revisá el usuario y la contraseña.
- **HTTP 403:** el usuario no tiene autorización para el servicio.
- **HTTP 404:** revisá la URL y que el servicio esté publicado en `/IWFND/V4_ADMIN`.
- **HTTP 502 o 503 en Cloud Foundry:** revisá que el Cloud Connector esté conectado
  y exponga el host y puerto del sistema.

## Despliegue en SAP BTP Cloud Foundry

Se despliega una sola app, `monitor-jobs`, con tres procesos en el mismo contenedor
(`start.sh`):

- El approuter (`@sap/approuter`): la única URL pública. Reenvía todo a Streamlit.
- Streamlit: escucha solo en `127.0.0.1:8501` dentro del contenedor y pide
  usuario y contraseña antes de mostrar el monitor.
- El proceso de avisos (`alertas.py`): revisa los jobs activos cada pocos minutos,
  aunque nadie tenga el monitor abierto, y envía los avisos por correo.

### Acceso con usuario y contraseña

Desde la versión 1.1.0, el monitor no usa el login de SAP (XSUAA, CIS ni role
collections): pide un usuario y una contraseña propios, compartidos por quienes
lo usan. Las versiones anteriores exigían el login de SAP y la role collection
`MonitorJobs_Viewer`.

El usuario y la contraseña no están en el código. Son dos variables de la app,
que se cargan a mano en el BTP Cockpit, en **Cloud Foundry → Spaces → el space →
la app → User-Provided Variables**; después hay que reiniciar la app:

| Variable | Valor |
| --- | --- |
| `MONITOR_USUARIO` | Usuario. Obligatoria. |
| `MONITOR_CLAVE` | Contraseña. Obligatoria. |
| `MONITOR_SESION_HORAS` | Horas que dura la sesión guardada. Opcional; 8 por defecto. |

Cada app tiene sus propias variables: la principal y la de modificaciones se
cargan por separado. Un despliegue nuevo conserva las que ya estén cargadas.

Cómo se comporta:

- **Sin las dos variables obligatorias, en BTP no entra nadie:** la app avisa que
  el acceso no está configurado. En una máquina local, sin variables no hay login.
- **La sesión sobrevive a una recarga.** Al iniciar sesión se guarda un pase
  firmado en una cookie del navegador. Al recargar o volver a entrar dentro del
  plazo, no se pide la contraseña.
- **Una pestaña abierta no se corta**, aunque pase el plazo. El plazo solo cuenta
  al recargar, al volver a entrar o cuando la pestaña se reconecta (por ejemplo,
  después de una suspensión del equipo o de un despliegue).
- **Cambiar la contraseña invalida todos los pases** emitidos con la anterior.
- **Cerrar sesión** está en el engranaje de la barra superior.
- **Cinco errores seguidos** desde un mismo origen obligan a esperar 30 segundos.

Al ser un usuario compartido, no queda registro de qué persona consultó, y
cualquiera que tenga la URL y las credenciales puede entrar desde internet.

### Avisos por correo de jobs demorados

Desde la versión 1.2.0, la app envía un correo cuando un job lleva en ejecución
(estado RUNNING) más minutos que el límite. La revisión corre en BTP todo el
tiempo, sin depender de que alguien tenga el monitor abierto.

Los avisos se activan cargando estas variables de la app en el BTP Cockpit, igual
que las del login, y reiniciándola. Sin las tres obligatorias, la app funciona
como siempre y no envía nada:

| Variable | Valor |
| --- | --- |
| `MONITOR_CORREO_USUARIO` | Cuenta que envía, por ejemplo una de Gmail. Obligatoria. |
| `MONITOR_CORREO_CLAVE` | Contraseña de esa cuenta. En Gmail, una contraseña de aplicación (requiere verificación en dos pasos). Obligatoria. |
| `MONITOR_CORREO_DESTINATARIOS` | Direcciones que reciben los avisos, separadas por coma. Obligatoria. |
| `MONITOR_CORREO_SERVIDOR` | Servidor SMTP. Opcional; `smtp.gmail.com` por defecto. |
| `MONITOR_CORREO_PUERTO` | Puerto SMTP con STARTTLS. Opcional; `587` por defecto. |
| `MONITOR_REVISION_MINUTOS` | Cada cuántos minutos se revisan los jobs. Opcional; `5` por defecto. Admite decimales (`0.5` son 30 segundos), entre 15 segundos y 60 minutos. |

El remitente es la propia cuenta: Gmail no permite enviar desde otra dirección.

El **límite de minutos** se cambia en el engranaje de la barra superior ("Avisar
por correo si un job corre más de"). Vale para todos los jobs y sistemas, y lo
toma la revisión siguiente. No se guarda de forma permanente: **al reiniciar o
desplegar la app vuelve a 5 minutos**.

Desde la versión 1.4.0, el interruptor **Avisos por correo** del mismo engranaje
apaga y enciende el envío sin reiniciar la app. Vale para todos los usuarios y lo
toma la revisión siguiente. Apagado, no sale ningún correo, tampoco el de un
sistema que no se puede consultar. Al encenderlo, un job que seguía corriendo
llega como «superó el límite». **Al reiniciar o desplegar la app vuelve a
encendido**; para una pausa que sobreviva a un reinicio hay que borrar la variable
`MONITOR_CORREO_DESTINATARIOS`.

Desde la versión 1.5.0, el campo **No avisar por estos jobs** del engranaje lleva
los nombres de los jobs que no deben generar correo, separados por coma. El `*`
funciona como comodín (`ZFI_CIERRE, ZMM*, *_NOCTURNO`). La lista vale para todos
los sistemas y para todos los usuarios, y la toma la revisión siguiente. Esos jobs
se siguen viendo en el monitor. Si se saca un job de la lista y sigue demorado,
llega como «superó el límite». **Al reiniciar o desplegar la app la lista se
vacía** y hay que cargarla de nuevo.

Cómo se comporta:

- **Qué se vigila:** todos los jobs activos de todos los sistemas con destination.
- **Cada cuánto:** según `MONITOR_REVISION_MINUTOS`. Solo se detecta un job que
  sigue corriendo en el momento de la revisión: uno que supera el límite y termina
  antes de la revisión siguiente no genera aviso. Con 5 minutos se escapan los
  jobs que superan el límite por menos de 5 minutos; con 1 minuto, casi ninguno.
  La consulta de jobs activos tarda una décima de segundo, así que revisar cada
  minuto no carga a SAP.
- **El correo va en HTML**, con el aspecto del monitor, y lleva también una versión
  en texto simple para los programas que no muestran HTML.
- **Un correo en cada revisión mientras el job siga corriendo.** El primero dice
  que superó el límite; los siguientes, que sigue en ejecución y cuánto lleva. No
  hay tope de cantidad ni aviso cuando termina. Los jobs de un mismo sistema que
  estén por encima del límite en una revisión van juntos en un correo. Con
  revisiones cada minuto, un job demorado genera un correo por minuto: una cuenta
  común de Gmail deja de enviar alrededor de los 500 correos por día.
- **Cada job lleva un botón «Ver en el monitor»**, que abre la app con ese sistema
  elegido, el nombre del job cargado y todas las fechas, y ejecuta la consulta. Si
  no hay sesión iniciada, primero pide el usuario y la contraseña. La dirección es
  la de la app que envía el correo.
- **Si no se puede consultar un sistema** tres revisiones seguidas, se envía un
  correo avisándolo, una sola vez por caída. No se avisa
  cuando vuelve a funcionar.
- **Si falla el envío**, se reintenta en la revisión siguiente.
- **Tras un reinicio o un despliegue** la app olvida qué jobs ya avisó: el correo
  siguiente de un job que sigue corriendo dice «superó el límite» en lugar de
  «sigue en ejecución».
- **Cada app con las variables cargadas envía por su cuenta.** Si la principal y la
  de modificaciones están encendidas y las dos las tienen, llegan dos correos.

Lo que hace el proceso se ve en `cf logs monitor-jobs --recent`, en las líneas que
empiezan con `[alertas]`.

### Versiones y despliegue con MTA

En la subcuenta `ips-dev` el monitor se despliega como paquete MTA, con dos
copias: la **principal** (`monitor-jobs`) y la de **modificaciones**
(`monitor-jobs-modificaciones`), que comparten los servicios y las destinations.

1. Hacé el cambio y subí `version` en `mta.yaml`.
2. `.\armar-paquete` arma `mta_archives\monitor-jobs_<versión>.mtar`. No pisa un
   paquete que ya existe.
3. `.\desplegar-modificaciones` lo sube a la copia de modificaciones.
4. Probado y aceptado, `.\desplegar-principal` sube ese mismo paquete a la
   principal.

Los dos scripts de despliegue muestran la subcuenta, la copia y las versiones
actuales, y piden confirmación. Con `-Simular` no despliegan nada, y con
`-Version 1.0.0` despliegan un paquete guardado, que es la forma de volver atrás.
Las demás subcuentas se siguen desplegando con `deploy.sh`.

Los sistemas se leen del **Destination service** en cada carga de página. Para
destinations `OnPremise`, cada consulta pasa por el proxy del **Connectivity
service** hasta el Cloud Connector, que la reenvía al sistema SAP.

### Requisitos

- Subcuenta con Cloud Foundry, una org y un space con rol Space Developer.
- Entitlements: **Cloud Foundry Runtime** (unos 1,5 GB), **Authorization and
  Trust Management Service** (plan `application`), **Destination service** (plan
  `lite`) y **Connectivity service** (plan `lite`).
- Cloud Connector conectado a la subcuenta.
- [CF CLI v8](https://github.com/cloudfoundry/cli/releases).

### Cloud Connector

En **Cloud To On-Premise**, agregá el sistema:

| Campo | Valor |
| --- | --- |
| Back-end Type | ABAP System |
| Protocol | HTTP |
| Internal Host / Port | `10.20.10.144` / `8000` |
| Virtual Host / Port | El host y puerto que va a usar la destination, por ejemplo los mismos |

En **Resources**, agregá la ruta `/sap/opu/odata4/sap/z_api_job_monitor_o4/`
con **Path and All Sub-Paths**.

### Desplegar desde BAS

```bash
cf login -a https://api.cf.us10-001.hana.ondemand.com
bash deploy.sh
```

`deploy.sh` crea los servicios de login, Destination y Connectivity, y sube la
app. Al terminar muestra la URL. La primera vez, cargá las variables
`MONITOR_USUARIO` y `MONITOR_CLAVE` de la app (ver "Acceso con usuario y
contraseña") y creá las destinations. El servicio de login de SAP que crea el
script ya no se usa desde la versión 1.1.0.

`vars.yml` define la URL: `suffix` debe ser único en la región y `domain` cambia
en una cuenta productiva (`cfapps.us10.hana.ondemand.com`).

Logs: `cf logs monitor-jobs --recent`.

### Destinations

En el BTP Cockpit, abrí **Connectivity → Destinations → Create Destination**:

| Campo | Valor |
| --- | --- |
| Name | Nombre técnico único, por ejemplo `s4_dev` |
| Type | `HTTP` |
| URL | Virtual host y puerto del Cloud Connector, por ejemplo `http://10.20.10.144:8000` |
| Proxy Type | `OnPremise` |
| Authentication | `BasicAuthentication` |
| User / Password | Usuario técnico con autorización para el servicio |
| Location ID | Solo si el Cloud Connector tiene uno configurado |

En **Additional Properties**, agregá:

| Propiedad | Valor |
| --- | --- |
| `monitorjobs.name` | Nombre visible del cliente. **Obligatoria**: sin ella la destination no aparece. |
| `monitorjobs.environment` | Ambiente visible, por ejemplo `PRD`, `QAS` o `DEV`. Opcional. |
| `monitorjobs.enabled` | `false` para ocultar el sistema sin borrar la destination. Opcional. |
| `sap-client` | Mandante, por ejemplo `100`. Opcional. |

Las altas, bajas y cambios aparecen en hasta 30 segundos al recargar la página.
El monitor ignora las destinations sin `monitorjobs.name`, incluidas las del
Monitor de CPI.

El monitor consulta con el usuario técnico de la destination. No admite
`PrincipalPropagation`.

## Archivos

- `app.py`: interfaz, filtros y visualización.
- `alertas.py`: proceso que revisa los jobs activos y envía los avisos por correo.
- `login.py` y `login.js`: acceso con usuario y contraseña, y pase de sesión
  guardado en el navegador.
- `mta.yaml`, `subcuentas/`, `armar-paquete`, `desplegar-modificaciones` y
  `desplegar-principal`: paquetes por versión y despliegue con MTA.
- `fiori.css`: aspecto SAP Fiori sobre Streamlit (shell bar, cabecera de página con
  la barra de filtros, tarjeta de la tabla y cabecera de objeto del detalle). Los
  colores base y la tipografía están en `.streamlit/config.toml`.
- `fiori_table.py`, `fiori_table.js` y `fiori_table.css`: tabla de jobs con el
  aspecto de una tabla Fiori, como componente de Streamlit. Dibuja las filas,
  ordena por columna y avisa a la app qué fila se eligió.
- `jobs.py`: consulta OData, paginación y lectura del JSON de jobs.
- `destinations.py`: sistemas desde el Destination service y proxy del Connectivity service.
- `secrets.example.toml`: plantilla para uso local.
- `deploy.sh`, `start.sh`, `cf_start.py`, `manifest.yml`, `vars.yml`, `runtime.txt`,
  `.cfignore`, `package.json`, `xs-app.json` y `xs-security.json`: despliegue en BTP.

## Verificación

Las pruebas usan credenciales ficticias y solicitudes simuladas:

```bash
.venv/bin/python -m unittest discover -s tests -v
```
