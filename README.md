# Bot de práctica del examen teórico B (Telegram)

Sin Gemini, sin Google Drive. Progreso y preguntas en SQLite (`/data/dgt.db`).

## Estado

| Fase | Estado |
|---|---|
| **Fase 0** — semilla principal `data_B.json` | ✅ Hecha: 2 945 válidas, 2 descartadas, 1 332 con explicación |
| **Fase 1** — descargador `revista.dgt.es` | ❌ Retirado: el scraper y sus dependencias se eliminaron; las preguntas ya importadas se quedan en la base |
| **Fase 2** — bot Telegram (modo examen) | ✅ Hecha: tests de 30 preguntas en 30 minutos, sin corrección durante el test, pausa/reanudar, avisos, resultado APTO/SUSPENSO y repaso de fallos |
| **Fase 3** — Google Sheets | ✅ Cableada dentro del bot (job queue, sin cron/systemd); pestañas `estadisticas` y `tests`; opcional si no se configura credencial |

## Arquitectura Raspberry Pi

`uname -m` en la máquina desde la que se construyó: `x86_64` (no es la Raspberry).
Verificado antes de entregar:

- `python:3.12-slim` publica imágenes para `linux/arm64/v8` (Pi 4/5 de 64 bits) y
  `linux/arm/v7` (Pi 3 / Zero 2 W de 32 bits). No cubre ARMv6 (Pi Zero 1 / Pi 1).
- Todas las dependencias de `requirements.txt` tienen rueda binaria para `arm64` y
  `armv7` con Python 3.12 (se comprobó con `pip download --platform`), y son
  puramente Python.
- En la Raspberry ejecuta `uname -m` para confirmar `aarch64` o `armv7l` antes de
  `docker compose up -d --build`; Docker elegirá la variante correcta automáticamente.

## Instalación en la Raspberry Pi

```bash
sudo apt-get update && sudo apt-get install -y docker.io docker-compose-plugin git
git clone <tu-repo> && cd test-driving-bot
mkdir -p data images credentials
cp .env.example .env
nano .env   # TELEGRAM_BOT_TOKEN y TELEGRAM_CHAT_ID (tu chat_id)
# Opcional Fase 3: copia la credencial de la cuenta de servicio a:
#   credentials/google_service_account.json
# y rellena GOOGLE_SPREADSHEET_ID en .env; comparte la hoja con el email de la cuenta de servicio.
docker compose up -d --build
```

En el primer arranque el bot crea `/data/dgt.db` e importa automáticamente la semilla
principal (`semilla/data_B.json`, 2 945 preguntas). No hay que ejecutar nada más.

Si tu usuario del host no es UID 1000, ajusta `RUN_UID`/`RUN_GID` (o exporta
`RUN_UID=$(id -u) RUN_GID=$(id -g)` antes de `docker compose up -d --build`).

### Imágenes de las preguntas

La semilla principal guarda **solo el nombre de fichero** en `imagen_url` (p. ej.
`6288.jpg`). Esas preguntas quedan con `activa = 2` (*imagen pendiente*) y **no se
preguntan** hasta que copies los ficheros a `./images/` en el host (montado en
`/data/images` en solo lectura):

```bash
cp /ruta/a/tus/imagenes/*.jpg images/
```

El bot las detecta cada 5 minutos y las activa (`activa = 1`); a partir de entonces
envía la foto **junto a la pregunta**. Además muestra siempre el nombre/URL de la
imagen debajo del enunciado.

### Semilla

La semilla principal (`semilla/data_B.json`) se importa sola al arrancar el bot
o con:

```bash
docker compose exec bot python -m dgt_bot importar-semilla
```

## Uso del bot

- `/start` — ayuda (no manda preguntas)
- `/test` — empezar un test de 30 preguntas en 30 minutos (si no hay 30 activas, explica cuántas hay y qué imágenes faltan)
- `/pausar` · `/reanudar` — parar y seguir el reloj (sobrevive a reinicios)
- `/terminar` — cerrar el test antes de tiempo (con preguntas sin responder queda *incompleto*)
- `/repaso` — resultado del último test cerrado y repaso de fallos
- `/stats` — totales, progreso de hoy (objetivo 120 = 4 tests), últimos tests y más falladas
- `/desfasar <id>` — marcar una pregunta como desfasada (`activa = 0`)
- `/activar <id>` — reactivar (si su imagen no está, vuelve a *imagen pendiente*)

Dentro del test solo se responde con **A / B / C**, se salta con **⏭** y se
vuelve a las saltadas con **↩**: no hay corrección hasta que el test se cierra.
Solo hay un test activo a la vez; se cierra al responder las 30, al agotarse
los 30 minutos o con `/terminar`, y avisa a los 15, 5 y 1 minuto. Los botones
de un test cerrado, pausado o vencido se rechazan.

Al cerrar aparece el resultado: **APTO** con 3 errores o menos (los fallos y
las preguntas sin responder cuentan como error) o **SUSPENSO**, con aciertos,
fallos, sin responder y tiempo. El botón lleva al repaso: los fallos uno a
uno (enunciado, mi respuesta, la correcta, la explicación y la foto, con botón
de *Desfasada*) y, aparte, las que quedaron sin responder. Las sin responder
no se anotan en el historial.

El progreso vive en `respuestas` (con `dia` en Europe/Madrid) y el test en las
tablas `tests` y `test_preguntas`, así que un reinicio no pierde nada.

Orden de selección: hasta 10 **falladas o en repaso** que lleven más tiempo sin
verse, el resto **nuevas** (fecha más reciente primero) y, si faltan, las vistas
hace más tiempo.

Solo responde a `TELEGRAM_CHAT_ID`; cualquier otro chat es ignorado. Sin puertos
abiertos: todo por long polling.

## Logs, actualización y copia de seguridad

```bash
# Logs en vivo (rotación: 10 MB × 3 ficheros)
docker compose logs -f --tail=100 bot
# También se guardan en ./data/bot.log (rotación: 2 MB × 3)

# Actualizar a una nueva versión
git pull
docker compose up -d --build

# Copia de seguridad en caliente (segura con WAL), desde el host:
python3 -c "import sqlite3; c=sqlite3.connect('data/dgt.db'); c.backup(sqlite3.connect('backup_dgt.db'))"
# Si el bot está parado también basta: cp data/dgt.db backup_dgt.db
```

Para restaurar: para el contenedor (`docker compose down`), sustituye `data/dgt.db`
por el backup (borra también `dgt.db-wal` y `dgt.db-shm` si existen) y vuelve a
levantar con `docker compose up -d`.

## Fase 3: Google Sheets

Al cerrar un test y a las **23:55 Europe/Madrid**, un job del propio bot vuelca
las pestañas `estadisticas` y `tests` reescribiendo cada hoja completa
(`resize` + `update` desde `A1`, sin filas duplicadas). Si falla, reintenta a
los 30 min, 2 h y 4 h; SQLite sigue mandando y el bot nunca se detiene. Sin
credencial o sin `GOOGLE_SPREADSHEET_ID`, el vuelco se omite.

## Pruebas

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q

# Cobertura del paquete (ahora en torno al 93 %)
.venv/bin/python -m coverage run -m pytest -q
.venv/bin/python -m coverage report
```
