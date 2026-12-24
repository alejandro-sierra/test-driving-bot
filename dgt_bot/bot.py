"""Fase 2: bot de Telegram (long polling) + tarea interna de las 23:55.

Solo responde al chat_id configurado. El progreso se guarda en SQLite
(respuestas.dia en Europe/Madrid), de modo que sobrevive a reinicios del bot.
"""

import asyncio
import html
import logging
import os
from logging.handlers import RotatingFileHandler
from dataclasses import dataclass
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputFile, Update
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    filters,
)
from telegram.ext.filters import BaseFilter

from .config import (
    ACTIVA,
    DB_PATH,
    IMAGEN_PENDIENTE,
    IMAGES_DIR,
    SEED_B_PATH,
)
from .db import conexion, fijar_activa, inicializar, resumen, sincronizar_imagenes
from .horario import hoy
from .seleccion import (
    BLOQUE,
    NUM_BLOQUES,
    OBJETIVO_DIARIO,
    elegir_pregunta,
    marcar_desfasada,
    progreso_diario,
    registrar_respuesta,
)
from .seed import importar_semilla_b
from .sheets import volcar_estadisticas

log = logging.getLogger(__name__)
ZONA_MADRID = ZoneInfo("Europe/Madrid")

RETRIES_SHEETS = (30 * 60, 2 * 60 * 60, 4 * 60 * 60)


@dataclass(frozen=True)
class Ajustes:
    token: str
    chat_id: int
    db_path: Path = DB_PATH
    images_dir: Path = IMAGES_DIR
    credencial_google: str | None = None
    spreadsheet_id: str | None = None
    hoja_sheets: str = "estadisticas"

    @classmethod
    def desde_entorno(cls) -> "Ajustes":
        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
        if not token or not chat_id:
            raise RuntimeError("Faltan TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID en .env")
        return cls(
            token=token,
            chat_id=int(chat_id),
            db_path=Path(os.getenv("DB_PATH", str(DB_PATH))),
            images_dir=Path(os.getenv("IMAGES_DIR", str(IMAGES_DIR))),
            credencial_google=os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE") or None,
            spreadsheet_id=os.getenv("GOOGLE_SPREADSHEET_ID") or None,
            hoja_sheets=os.getenv("GOOGLE_SHEET_NAME", "estadisticas"),
        )


class SoloMiChat(BaseFilter):
    def __init__(self, chat_id: int):
        self.chat_id = chat_id

    def filter(self, update: Update) -> bool:
        return bool(update.effective_chat and update.effective_chat.id == self.chat_id)


def _esc(texto) -> str:
    return html.escape(str(texto or ""))


def es_imagen_local(imagen_url: str | None) -> bool:
    return bool(imagen_url) and "://" not in imagen_url


def ruta_imagen(ajustes: Ajustes, imagen_url: str | None) -> Path | None:
    if not es_imagen_local(imagen_url):
        return None
    ruta = ajustes.images_dir / imagen_url
    return ruta if ruta.is_file() else None


def teclado_pregunta(pregunta_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("A", callback_data=f"r:{pregunta_id}:a"),
                InlineKeyboardButton("B", callback_data=f"r:{pregunta_id}:b"),
                InlineKeyboardButton("C", callback_data=f"r:{pregunta_id}:c"),
            ],
            [
                InlineKeyboardButton("⏭ Siguiente", callback_data="n:next"),
                InlineKeyboardButton("⛔ Desfasada", callback_data=f"x:{pregunta_id}"),
            ],
        ]
    )


def texto_pregunta(fila, prog: dict) -> str:
    negrita = "<b>"
    fin = "</b>"
    linea = (
        f"{negrita}Pregunta {prog['respondidas'] + 1}/{OBJETIVO_DIARIO}"
        f" · Bloque {prog['bloque_actual']}/{NUM_BLOQUES}{fin}\n"
        f"{_esc(fila['enunciado'])}\n\n"
        f"A) {_esc(fila['opcion_a'])}\n"
        f"B) {_esc(fila['opcion_b'])}\n"
        f"C) {_esc(fila['opcion_c'])}"
    )
    if fila["imagen_url"]:
        linea += f"\n\n🖼 Imagen: {_esc(fila['imagen_url'])}"
    return linea


async def enviar_pregunta(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    ajustes: Ajustes,
    *,
    excluir_id: int | None = None,
) -> None:
    with conexion(ajustes.db_path) as conn:
        dia = hoy()
        prog = progreso_diario(conn, dia)
        if prog["respondidas"] >= OBJETIVO_DIARIO:
            await context.bot.send_message(
                chat_id,
                f"🎯 Objetivo diario completado: {prog['respondidas']}/{OBJETIVO_DIARIO} "
                f"({prog['aciertos']} aciertos, {prog['fallos']} fallos). ¡Mañana más!",
            )
            return
        ultimo = context.application.bot_data.get("ultimo_id")
        fila = elegir_pregunta(conn, dia, ultimo_id=excluir_id or ultimo)
        if fila is None:
            await context.bot.send_message(
                chat_id, "No hay preguntas activas disponibles (revisa activa o /activar)."
            )
            return

    caption = texto_pregunta(fila, prog)
    markup = teclado_pregunta(fila["id"])
    ruta = ruta_imagen(ajustes, fila["imagen_url"])
    try:
        if ruta is not None:
            await context.bot.send_photo(
                chat_id=chat_id,
                photo=InputFile(str(ruta)),
                caption=caption,
                reply_markup=markup,
                parse_mode="HTML",
            )
        else:
            await context.bot.send_message(
                chat_id=chat_id,
                text=caption,
                reply_markup=markup,
                parse_mode="HTML",
            )
    except TelegramError as exc:
        log.exception("Error al enviar pregunta %s", fila["id"])
        await context.bot.send_message(
            chat_id, f"⚠️ No se pudo enviar la pregunta ({exc}). Prueba /siguiente."
        )
        return
    context.application.bot_data["ultimo_id"] = fila["id"]


async def _resumen_bloque(context, chat_id: int, prog: dict) -> None:
    numero = prog["respondidas"] // BLOQUE
    await context.bot.send_message(
        chat_id,
        f"📊 Bloque {numero}/{NUM_BLOQUES} completado · "
        f"Llevas {prog['respondidas']}/{OBJETIVO_DIARIO} "
        f"({prog['aciertos']} aciertos, {prog['fallos']} fallos).",
    )


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    ajustes: Ajustes = context.application.bot_data["ajustes"]
    await context.bot.send_message(
        update.effective_chat.id,
        "🚗 Bot de práctica B listo. 120 preguntas/día en 4 bloques de 30.\n"
        "Usa /siguiente, /estado o /desfasar <id>.",
    )
    await enviar_pregunta(context, update.effective_chat.id, ajustes)


async def cmd_siguiente(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    ajustes: Ajustes = context.application.bot_data["ajustes"]
    await enviar_pregunta(context, update.effective_chat.id, ajustes)


async def cmd_estado(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    ajustes: Ajustes = context.application.bot_data["ajustes"]
    with conexion(ajustes.db_path) as conn:
        prog = progreso_diario(conn, hoy())
    res = resumen(ajustes.db_path)
    lines = [
        f"📅 Hoy ({prog['dia']}): {prog['respondidas']}/{prog['objetivo']} "
        f"· {prog['aciertos']} aciertos · {prog['fallos']} fallos "
        f"· Bloque {prog['bloque_actual']}/{prog['num_bloques']}",
        f"Activas: {res['activas']} | Imagen pendiente: {res['imagen_pendiente']} "
        f"| Desfasadas: {res['desfasadas']}",
    ]
    for b in prog["bloques"]:
        lines.append(f"  Bloque {b['num']}: {b['total']}/30 ({b['aciertos']} aciertos)")
    await context.bot.send_message(update.effective_chat.id, "\n".join(lines))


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
            n = fijar_activa(conn, ids=[pid], activa=IMAGEN_PENDIENTE)
            mensaje = f"🖼 Pregunta #{pid} sigue con imagen pendiente: pon {fila['imagen_url']} en /data/images."
        else:
            n = fijar_activa(conn, ids=[pid], activa=ACTIVA)
            mensaje = f"✅ Pregunta #{pid} activada."
    await context.bot.send_message(update.effective_chat.id, mensaje)


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    ajustes: Ajustes = context.application.bot_data["ajustes"]
    chat_id = update.effective_chat.id
    if chat_id != ajustes.chat_id:
        log.warning("Callback ignorado de chat no autorizado: %s", chat_id)
        return
    query = update.callback_query
    await query.answer()
    datos = query.data or ""

    if datos.startswith("r:"):
        _, pid_s, letra = datos.split(":", 2)
        pid = int(pid_s)
        dia = hoy()
        with conexion(ajustes.db_path) as conn:
            resultado = registrar_respuesta(conn, pid, letra, dia)
            prog = progreso_diario(conn, dia)
        await query.edit_message_reply_markup(reply_markup=None)
        if resultado is None:
            await context.bot.send_message(
                chat_id, "Esta pregunta ya fue respondida hoy o está inactiva."
            )
            return
        acierto, fila = resultado
        correcta = fila["correcta"].upper()
        if acierto:
            texto = f"✅ <b>¡Correcto!</b> ({correcta})"
        else:
            texto = (
                f"❌ <b>Incorrecta.</b> La correcta es {correcta}: "
                f"{_esc(fila['opcion_' + fila['correcta']])}"
            )
        if fila["explicacion"]:
            texto += f"\n\n📖 {_esc(fila['explicacion'])}"
        if fila["imagen_url"]:
            texto += f"\n\n🖼 Imagen: {_esc(fila['imagen_url'])}"
        await context.bot.send_message(chat_id, texto, parse_mode="HTML")

        if prog["respondidas"] % BLOQUE == 0:
            await _resumen_bloque(context, chat_id, prog)
        if prog["respondidas"] < OBJETIVO_DIARIO:
            await enviar_pregunta(context, chat_id, ajustes, excluir_id=pid)
        return

    if datos.startswith("x:"):
        pid = int(datos.split(":", 1)[1])
        with conexion(ajustes.db_path) as conn:
            ok = marcar_desfasada(conn, pid)
        await query.edit_message_reply_markup(reply_markup=None)
        await context.bot.send_message(
            chat_id,
            f"⛔ Pregunta #{pid} marcada como desfasada." if ok else "No se pudo desfasar.",
        )
        await enviar_pregunta(context, chat_id, ajustes, excluir_id=pid)
        return

    if datos == "n:next":
        await query.edit_message_reply_markup(reply_markup=None)
        await enviar_pregunta(context, chat_id, ajustes)


async def job_sync_imagenes(context: ContextTypes.DEFAULT_TYPE) -> None:
    ajustes: Ajustes = context.application.bot_data["ajustes"]
    with conexion(ajustes.db_path) as conn:
        n = sincronizar_imagenes(conn, ajustes.images_dir)
    if n:
        log.info("Activadas %d preguntas con imagen disponible", n)
        await context.bot.send_message(
            ajustes.chat_id, f"🖼 {n} preguntas con imagen disponible: ya se incluirán."
        )


async def _volcar_con_reintento(context: ContextTypes.DEFAULT_TYPE, intento: int = 0) -> None:
    ajustes: Ajustes = context.application.bot_data["ajustes"]
    try:
        n = await asyncio.to_thread(
            volcar_estadisticas,
            db_path=ajustes.db_path,
            credencial=ajustes.credencial_google,
            spreadsheet_id=ajustes.spreadsheet_id,
            hoja=ajustes.hoja_sheets,
        )
        log.info("Vuelco a Sheets (intento %d): %d filas", intento, n)
    except Exception:
        log.exception("Fallo el vuelco a Google Sheets (intento %d); SQLite manda", intento)
        if intento < len(RETRIES_SHEETS):
            espera = RETRIES_SHEETS[intento]
            context.job_queue.run_once(
                lambda ctx: _volcar_con_reintento(ctx, intento + 1),
                when=espera,
                name=f"sheets_retry_{intento + 1}",
            )


async def job_sheets(context: ContextTypes.DEFAULT_TYPE) -> None:
    await _volcar_con_reintento(context, 0)


async def post_init(application: Application) -> None:
    ajustes: Ajustes = application.bot_data["ajustes"]
    aplicadas = inicializar(ajustes.db_path)
    for version in aplicadas:
        log.info("Migración aplicada: %s", version)
    with conexion(ajustes.db_path) as conn:
        n = conn.execute("SELECT COUNT(*) FROM preguntas").fetchone()[0]
        if n == 0 and SEED_B_PATH.is_file():
            import json
            stats = importar_semilla_b(json.loads(SEED_B_PATH.read_text(encoding="utf-8")), conn)
            log.info("Semilla principal importada: %s", stats)
        activadas = sincronizar_imagenes(conn, ajustes.images_dir)
    if activadas:
        log.info("Imágenes ya disponibles: %d preguntas activadas", activadas)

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
    log.info("Bot listo para chat_id=%s", ajustes.chat_id)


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
    app.add_handler(CommandHandler("siguiente", cmd_siguiente, filters=solo))
    app.add_handler(CommandHandler("estado", cmd_estado, filters=solo))
    app.add_handler(CommandHandler("desfasar", cmd_desfasar, filters=solo))
    app.add_handler(CommandHandler("activar", cmd_activar, filters=solo))
    app.add_handler(CallbackQueryHandler(on_callback))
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
