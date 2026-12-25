"""Tareas programadas: reloj del test, imágenes, Sheets y arranque.

Viven dentro del bot (job queue): sin cron ni systemd. Ninguna tarea
bloquea el chat: los vuelcos van con asyncio.to_thread y reintentos.
"""

import asyncio
import json
import logging
from datetime import time
from zoneinfo import ZoneInfo

from telegram.ext import Application, ContextTypes

from .ajustes import Ajustes
from .config import SEED_B_PATH
from .db import conexion, inicializar, sincronizar_imagenes
from .envio import enviar_cierre
from .examen import evaluar_reloj
from .seed import importar_semilla_b
from .sheets import volcar_hojas

log = logging.getLogger(__name__)
ZONA_MADRID = ZoneInfo("Europe/Madrid")

RETRIES_SHEETS = (30 * 60, 2 * 60 * 60, 4 * 60 * 60)


async def job_reloj(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Cierra el test cuando se agota el tiempo y manda los avisos 15/5/1.

    Los flags de aviso y el tiempo viven en SQLite, así que un reinicio no
    repite avisos ni alarga el test.
    """
    ajustes: Ajustes = context.application.bot_data["ajustes"]
    with conexion(ajustes.db_path) as conn:
        accion = evaluar_reloj(conn)
    if accion is None:
        return
    if accion[0] == "cerrado":
        log.info("Test #%s cerrado por tiempo", accion[1]["id"])
        await enviar_cierre(context.bot, ajustes.chat_id, accion[1])
        programar_vuelco(context, f"cierre_{accion[1]['id']}")
        return
    _, test_id, minutos = accion
    log.info("Aviso de %s min para el test #%s", minutos, test_id)
    await context.bot.send_message(
        ajustes.chat_id, _texto_aviso(test_id, minutos)
    )


def _texto_aviso(test_id: int, minutos: int) -> str:
    if minutos == 1:
        return f"⏳ ¡Queda 1 minuto para acabar el test #{test_id}!"
    return f"⏳ Quedan {minutos} minutos para el test #{test_id}."


async def job_sync_imagenes(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Activa las preguntas cuya foto ya está en ./images y avisa."""
    ajustes: Ajustes = context.application.bot_data["ajustes"]
    with conexion(ajustes.db_path) as conn:
        n = sincronizar_imagenes(conn, ajustes.images_dir)
    if n:
        log.info("Activadas %d preguntas con imagen disponible", n)
        await context.bot.send_message(
            ajustes.chat_id, f"🖼 {n} preguntas con imagen disponible: ya se incluirán."
        )


async def _volcar_con_reintento(
    context: ContextTypes.DEFAULT_TYPE, intento: int = 0
) -> None:
    ajustes: Ajustes = context.application.bot_data["ajustes"]
    try:
        conteo = await asyncio.to_thread(
            volcar_hojas,
            db_path=ajustes.db_path,
            credencial=ajustes.credencial_google,
            spreadsheet_id=ajustes.spreadsheet_id,
            hoja=ajustes.hoja_sheets,
        )
        if conteo:
            resumen = ", ".join(
                f"{titulo}: {n}" for titulo, n in sorted(conteo.items())
            )
            log.info("Vuelco a Sheets (intento %d): %s", intento, resumen)
    except Exception:
        log.exception("Fallo el vuelco a Google Sheets (intento %d); SQLite manda", intento)
        if intento < len(RETRIES_SHEETS):
            espera = RETRIES_SHEETS[intento]
            context.job_queue.run_once(
                lambda ctx: _volcar_con_reintento(ctx, intento + 1),
                when=espera,
                name=f"sheets_retry_{intento + 1}",
            )


def programar_vuelco(origen, motivo: str) -> None:
    """Vuelca a Sheets en segundo plano; nunca bloquea el chat.

    `origen` es la Application o el Context (ambos con `job_queue` y
    `bot_data`). Si Sheets no está configurado no se programa nada.
    """
    ajustes: Ajustes = origen.bot_data["ajustes"]
    if not (ajustes.credencial_google and ajustes.spreadsheet_id):
        return
    origen.job_queue.run_once(
        lambda ctx: _volcar_con_reintento(ctx, 0),
        when=0,
        name=f"sheets_{motivo}",
    )


async def job_sheets(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Vuelco diario de las dos pestañas a las 23:55."""
    await _volcar_con_reintento(context, 0)


async def post_init(application: Application) -> None:
    """Arranque: migraciones, semilla, imágenes, tests vencidos y jobs."""
    ajustes: Ajustes = application.bot_data["ajustes"]
    aplicadas = inicializar(ajustes.db_path)
    for version in aplicadas:
        log.info("Migración aplicada: %s", version)
    with conexion(ajustes.db_path) as conn:
        n = conn.execute("SELECT COUNT(*) FROM preguntas").fetchone()[0]
        if n == 0 and SEED_B_PATH.is_file():
            stats = importar_semilla_b(
                json.loads(SEED_B_PATH.read_text(encoding="utf-8")), conn
            )
            log.info("Semilla principal importada: %s", stats)
        activadas = sincronizar_imagenes(conn, ajustes.images_dir)
    if activadas:
        log.info("Imágenes ya disponibles: %d preguntas activadas", activadas)

    # Un test que venció mientras el bot estaba caído se cierra al arrancar.
    with conexion(ajustes.db_path) as conn:
        accion = evaluar_reloj(conn)
    if accion is not None and accion[0] == "cerrado":
        log.info("Test #%s vencido durante el reinicio", accion[1]["id"])
        await application.bot.send_message(
            ajustes.chat_id,
            "⏰ Se acabó el tiempo mientras el bot estaba fuera.",
        )
        await enviar_cierre(application.bot, ajustes.chat_id, accion[1])
        programar_vuelco(application, f"cierre_{accion[1]['id']}")

    # Toda la programación vive dentro del bot: sin cron ni systemd.
    application.job_queue.run_daily(
        job_sheets,
        time=time(23, 55, tzinfo=ZONA_MADRID),
        name="sheets_2355",
    )
    application.job_queue.run_repeating(
        job_sync_imagenes,
        interval=300,
        first=10,
        name="sync_imagenes",
    )
    application.job_queue.run_repeating(
        job_reloj,
        interval=30,
        first=15,
        name="reloj_test",
    )
    log.info("Bot listo para chat_id=%s", ajustes.chat_id)
