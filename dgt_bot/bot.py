"""Bot de Telegram: comandos de usuario, montaje de la aplicación y arranque.

La lógica del test está en `examen.py`, sus comandos en `comandos_examen.py`
y `comandos_repaso.py`, las tareas programadas en `tareas.py` y los envíos
en `envio.py`. Aquí queda lo general: ayuda, gestión de preguntas, /stats y
el cableado de handlers.
"""

import logging
import os
from logging.handlers import RotatingFileHandler

from telegram import Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

from .ajustes import Ajustes, SoloMiChat
from .config import ACTIVA, IMAGEN_PENDIENTE
from .comandos_examen import (
    cmd_pausar,
    cmd_reanudar,
    cmd_terminar,
    cmd_test,
    on_callback_examen,
)
from .comandos_repaso import cmd_repaso, on_callback_repaso
from .db import conexion, fijar_activa
from .envio import ruta_imagen
from .estadisticas import texto_stats
from .horario import hoy
from .seleccion import marcar_desfasada
from .tareas import post_init

log = logging.getLogger(__name__)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Solo ayuda: el test se arranca con /test."""
    await context.bot.send_message(
        update.effective_chat.id,
        "🚗 <b>Bot de práctica del carnet B</b>\n\n"
        "/test — empezar un test de 30 preguntas en 30 minutos\n"
        "/pausar · /reanudar — parar y seguir el reloj del test\n"
        "/terminar — cerrar el test antes de tiempo\n"
        "/repaso — resultado y repaso del último test cerrado\n"
        "/stats — estadísticas, progreso de hoy y últimos tests\n"
        "/desfasar &lt;id&gt; — marcar una pregunta como desfasada\n"
        "/activar &lt;id&gt; — reactivar una pregunta\n\n"
        "Dentro del test: responde con A/B/C, salta con ⏭ y vuelve a las "
        "saltadas con ↩.",
        parse_mode="HTML",
    )


async def cmd_desfasar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    ajustes: Ajustes = context.application.bot_data["ajustes"]
    if not context.args or not context.args[0].isdigit():
        await context.bot.send_message(
            update.effective_chat.id, "Uso: /desfasar <id de pregunta>"
        )
        return
    pid = int(context.args[0])
    with conexion(ajustes.db_path) as conn:
        ok = marcar_desfasada(conn, pid)
    await context.bot.send_message(
        update.effective_chat.id,
        f"⛔ Pregunta #{pid} marcada como desfasada." if ok else f"Pregunta #{pid} no encontrada o ya desfasada.",
    )


async def cmd_activar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    ajustes: Ajustes = context.application.bot_data["ajustes"]
    if not context.args or not context.args[0].isdigit():
        await context.bot.send_message(
            update.effective_chat.id, "Uso: /activar <id de pregunta>"
        )
        return
    pid = int(context.args[0])
    with conexion(ajustes.db_path) as conn:
        fila = conn.execute(
            "SELECT imagen_url, activa FROM preguntas WHERE id = ?", (pid,)
        ).fetchone()
        if fila is None:
            await context.bot.send_message(update.effective_chat.id, "Pregunta no encontrada.")
            return
        if fila["imagen_url"] and ruta_imagen(ajustes, fila["imagen_url"]) is None:
            fijar_activa(conn, ids=[pid], activa=IMAGEN_PENDIENTE)
            mensaje = f"🖼 Pregunta #{pid} sigue con imagen pendiente: pon {fila['imagen_url']} en /data/images."
        else:
            fijar_activa(conn, ids=[pid], activa=ACTIVA)
            mensaje = f"✅ Pregunta #{pid} activada."
    await context.bot.send_message(update.effective_chat.id, mensaje)


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Totales, progreso de hoy, últimos tests y preguntas más falladas."""
    ajustes: Ajustes = context.application.bot_data["ajustes"]
    with conexion(ajustes.db_path) as conn:
        texto = texto_stats(conn, hoy())
    await context.bot.send_message(
        update.effective_chat.id, texto, parse_mode="HTML"
    )


def crear_aplicacion(ajustes: Ajustes) -> Application:
    app = (
        Application.builder()
        .token(ajustes.token)
        .post_init(post_init)
        .build()
    )
    app.bot_data["ajustes"] = ajustes
    solo = SoloMiChat(ajustes.chat_id)
    app.add_handler(CommandHandler("start", cmd_start, filters=solo))
    app.add_handler(CommandHandler("test", cmd_test, filters=solo))
    app.add_handler(CommandHandler("repaso", cmd_repaso, filters=solo))
    app.add_handler(CommandHandler("stats", cmd_stats, filters=solo))
    app.add_handler(CommandHandler("pausar", cmd_pausar, filters=solo))
    app.add_handler(CommandHandler("reanudar", cmd_reanudar, filters=solo))
    app.add_handler(CommandHandler("terminar", cmd_terminar, filters=solo))
    app.add_handler(CommandHandler("desfasar", cmd_desfasar, filters=solo))
    app.add_handler(CommandHandler("activar", cmd_activar, filters=solo))
    # Los callbacks "t:..." son los del test en curso y "p:..." del repaso.
    app.add_handler(CallbackQueryHandler(on_callback_examen, pattern=r"^t:"))
    app.add_handler(CallbackQueryHandler(on_callback_repaso, pattern=r"^p:"))
    return app


def ejecutar_bot() -> None:
    ajustes = Ajustes.desde_entorno()
    nivel = getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO)
    ajustes.db_path.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=nivel,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(),
            RotatingFileHandler(
                ajustes.db_path.parent / "bot.log",
                maxBytes=2_000_000,
                backupCount=3,
                encoding="utf-8",
            ),
        ],
    )
    crear_aplicacion(ajustes).run_polling(
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=True,
    )
