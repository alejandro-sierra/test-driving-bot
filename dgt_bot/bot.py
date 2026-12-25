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

from telegram import InputFile, Update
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
    DESFASADA,
    IMAGEN_PENDIENTE,
    IMAGES_DIR,
    SEED_B_PATH,
)
from .db import (
    conexion,
    estado_imagenes,
    fijar_activa,
    inicializar,
    sincronizar_imagenes,
)
from .estadisticas import texto_stats
from .examen import (
    LIMITE_PREGUNTAS,
    cerrar_test,
    comprobar_vencido,
    crear_test,
    evaluar_reloj,
    marcar_saltada,
    obtener_test,
    pausar_test,
    posiciones_pendientes,
    posiciones_saltadas,
    posiciones_tipo,
    pregunta_de_posicion,
    reanudar_test,
    responder,
    restante_s,
    siguiente_sin_responder,
    siguiente_tipo,
    teclado_repaso,
    teclado_resultado,
    teclado_saltadas,
    teclado_test,
    test_abierto,
    texto_repaso,
    texto_resultado,
    texto_test,
    ultimo_test_cerrado,
)
from .horario import hoy
from .seleccion import marcar_desfasada
from .seed import importar_semilla_b
from .sheets import volcar_hojas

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
            n = fijar_activa(conn, ids=[pid], activa=IMAGEN_PENDIENTE)
            mensaje = f"🖼 Pregunta #{pid} sigue con imagen pendiente: pon {fila['imagen_url']} en /data/images."
        else:
            n = fijar_activa(conn, ids=[pid], activa=ACTIVA)
            mensaje = f"✅ Pregunta #{pid} activada."
    await context.bot.send_message(update.effective_chat.id, mensaje)


def _texto_pocas_activas(conn, activas: int) -> str:
    """Explica por qué no hay preguntas suficientes para un test."""
    img = estado_imagenes(conn)
    pendientes = conn.execute(
        "SELECT COUNT(*) FROM preguntas WHERE activa = ?", (IMAGEN_PENDIENTE,)
    ).fetchone()[0]
    desfasadas = conn.execute(
        "SELECT COUNT(*) FROM preguntas WHERE activa = ?", (DESFASADA,)
    ).fetchone()[0]
    lineas = [
        f"⚠️ No hay {LIMITE_PREGUNTAS} preguntas activas para un test: hay {activas}.",
        "",
        f"· Activas: {activas}",
        f"· Imagen pendiente: {pendientes} (les falta el fichero en ./images)",
        f"· Desfasadas: {desfasadas}",
        f"· Imágenes que faltan: {img['faltantes']} de {img['nombres']} nombres"
        f" distintos ({img['faltan_filas']} preguntas afectadas)",
    ]
    if img["nombres_faltantes"]:
        muestra = ", ".join(img["nombres_faltantes"][:5])
        lineas.append(f"  Ejemplo: {muestra}…")
    lineas += [
        "",
        "Copia las fotos a ./images (el bot las activa solo cada 5 minutos) "
        "o reactiva preguntas con /activar <id>.",
    ]
    return "\n".join(lineas)


async def cmd_test(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Empieza un test de 30 preguntas; explica si no hay activas suficientes."""
    ajustes: Ajustes = context.application.bot_data["ajustes"]
    chat_id = update.effective_chat.id
    test_id = None
    with conexion(ajustes.db_path) as conn:
        en_curso = test_abierto(conn)
        if en_curso is not None:
            pendientes = len(posiciones_pendientes(conn, en_curso["id"]))
            if en_curso["estado"] == "pausado":
                mensaje = (
                    f"⏸ Hay un test en pausa (#{en_curso['id']}) con "
                    f"{pendientes} preguntas por responder.\n"
                    "Continúa con /reanudar o ciérralo con /terminar."
                )
            else:
                mensaje = (
                    f"🧪 Ya hay un test en curso (#{en_curso['id']}): "
                    f"quedan {pendientes} preguntas por responder.\n"
                    "Contesta o salta para avanzar (o /terminar para cerrarlo)."
                )
        else:
            activas = conn.execute(
                "SELECT COUNT(*) FROM preguntas WHERE activa = 1"
            ).fetchone()[0]
            if activas < LIMITE_PREGUNTAS:
                mensaje = _texto_pocas_activas(conn, activas)
            else:
                try:
                    test_id = crear_test(conn)
                except ValueError as exc:
                    mensaje = f"⚠️ No se pudo empezar el test: {exc}."
    if test_id is None:
        await context.bot.send_message(chat_id, mensaje)
        return
    await enviar_pregunta_test(context, chat_id, ajustes, test_id, 1)


async def _enviar_html(
    bot,
    chat_id: int,
    ajustes: Ajustes,
    texto: str,
    markup,
    imagen_url: str | None,
    etiqueta: str,
):
    """Manda la foto con el texto de pie si hay imagen local; si no, solo texto.

    Devuelve el mensaje enviado, o None si Telegram no acepta nada.
    """
    ruta = ruta_imagen(ajustes, imagen_url)
    try:
        if ruta is not None:
            try:
                return await bot.send_photo(
                    chat_id=chat_id,
                    photo=InputFile(str(ruta)),
                    caption=texto,
                    reply_markup=markup,
                    parse_mode="HTML",
                )
            except TelegramError:
                # Sin foto no se puede publicar la pregunta: se intenta como texto.
                log.warning("Foto no enviada en %s, se intenta texto", etiqueta)
        return await bot.send_message(
            chat_id, texto, reply_markup=markup, parse_mode="HTML"
        )
    except TelegramError as exc:
        log.exception("Error al enviar %s", etiqueta)
        await bot.send_message(
            chat_id, f"⚠️ No se pudo enviar la pregunta ({exc})."
        )
        return None


async def enviar_pregunta_test(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, ajustes: Ajustes,
    test_id: int, posicion: int,
) -> None:
    """Manda la pregunta de esa posición con sus botones y guarda el mensaje."""
    with conexion(ajustes.db_path) as conn:
        fila = pregunta_de_posicion(conn, test_id, posicion)
        if fila is None:
            return
        total = conn.execute(
            "SELECT COUNT(*) FROM test_preguntas WHERE test_id = ?", (test_id,)
        ).fetchone()[0]
        saltadas = [
            p for p in posiciones_saltadas(conn, test_id) if p != posicion
        ]
    markup = teclado_test(test_id, posicion, len(saltadas))
    mensaje = await _enviar_html(
        context.bot,
        chat_id,
        ajustes,
        texto_test(fila, total),
        markup,
        fila["imagen_url"],
        f"test {test_id}, pregunta {posicion}",
    )
    if mensaje is None:
        return
    with conexion(ajustes.db_path) as conn:
        conn.execute(
            "UPDATE tests SET mensaje_id = ? WHERE id = ?",
            (mensaje.message_id, test_id),
        )


async def enviar_cierre(bot, chat_id: int, test) -> None:
    """Resultado al cerrar el test, con el botón para repasar."""
    await bot.send_message(
        chat_id,
        texto_resultado(test),
        parse_mode="HTML",
        reply_markup=teclado_resultado(test),
    )


def _texto_aviso(test_id: int, minutos: int) -> str:
    if minutos == 1:
        return f"⏳ ¡Queda 1 minuto para acabar el test #{test_id}!"
    return f"⏳ Quedan {minutos} minutos para el test #{test_id}."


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
    await context.bot.send_message(ajustes.chat_id, _texto_aviso(test_id, minutos))


async def cmd_pausar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    ajustes: Ajustes = context.application.bot_data["ajustes"]
    with conexion(ajustes.db_path) as conn:
        abierto = test_abierto(conn)
        if abierto is None:
            mensaje = "No hay ningún test en curso."
        else:
            error = pausar_test(conn, abierto["id"])
            mensaje = error or (
                "⏸ Test en pausa: el tiempo no corre. "
                "Continúa con /reanudar."
            )
    await context.bot.send_message(update.effective_chat.id, mensaje)


async def cmd_reanudar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    ajustes: Ajustes = context.application.bot_data["ajustes"]
    with conexion(ajustes.db_path) as conn:
        abierto = test_abierto(conn)
        if abierto is None:
            mensaje = "No hay ningún test en curso."
        else:
            error = reanudar_test(conn, abierto["id"])
            if error is None:
                restante = restante_s(obtener_test(conn, abierto["id"]))
                minutos, segundos = divmod(restante, 60)
                mensaje = f"▶️ Test reanudado: quedan {minutos} min {segundos} s."
            else:
                mensaje = error
    await context.bot.send_message(update.effective_chat.id, mensaje)


async def cmd_terminar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Termina el test antes de tiempo (contando lo que quede sin responder)."""
    ajustes: Ajustes = context.application.bot_data["ajustes"]
    cerrado = None
    mensaje = "No hay ningún test en curso."
    with conexion(ajustes.db_path) as conn:
        abierto = test_abierto(conn)
        if abierto is not None:
            # Si el tiempo ya se agotó, manda el cierre por tiempo: eso no es
            # un "/terminar" incompleto sino un vencimiento normal.
            cerrado = comprobar_vencido(conn, abierto) or cerrar_test(
                conn, abierto["id"], terminado_manualmente=True
            )
    if cerrado is not None:
        await enviar_cierre(context.bot, update.effective_chat.id, cerrado)
        programar_vuelco(context, f"cierre_{cerrado['id']}")
        return
    await context.bot.send_message(update.effective_chat.id, mensaje)


async def cmd_repaso(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Muestra el resultado del último test cerrado y sus botones de repaso."""
    ajustes: Ajustes = context.application.bot_data["ajustes"]
    with conexion(ajustes.db_path) as conn:
        test = ultimo_test_cerrado(conn)
        if test is None:
            mensaje = "Aún no hay ningún test cerrado."
            markup = None
        else:
            mensaje = texto_resultado(test)
            markup = teclado_resultado(test)
            if markup is None:
                mensaje += "\n\n🎉 Nada que repasar: todo acertado."
            else:
                mensaje += "\n\nElige lo que quieres repasar."
    await context.bot.send_message(
        update.effective_chat.id,
        mensaje,
        parse_mode="HTML",
        reply_markup=markup,
    )


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Totales, progreso de hoy, últimos tests y preguntas más falladas."""
    ajustes: Ajustes = context.application.bot_data["ajustes"]
    with conexion(ajustes.db_path) as conn:
        texto = texto_stats(conn, hoy())
    await context.bot.send_message(
        update.effective_chat.id, texto, parse_mode="HTML"
    )


async def enviar_repaso(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    ajustes: Ajustes,
    fila,
    tipo: str,
    siguiente: int | None,
) -> None:
    """Manda una pregunta del repaso: mi respuesta, la correcta y la explicación."""
    await _enviar_html(
        context.bot,
        chat_id,
        ajustes,
        texto_repaso(fila, tipo),
        teclado_repaso(fila["test_id"], fila, tipo, siguiente),
        fila["imagen_url"],
        f"repaso del test {fila['test_id']}, pregunta {fila['posicion']}",
    )


def _planificar_repaso(conn, test_id: int, partes: list[str]) -> tuple:
    """Decide qué hace una pulsación del repaso, solo con BD (sin awaits).

    Solo se repasa un test cerrado. Devuelve ("menu", test)
    | ("pregunta", fila, tipo, siguiente) | ("desfasada", pregunta_id)
    | ("alerta", texto) | ("nada",).
    """
    test = obtener_test(conn, test_id)
    if test is None:
        return ("alerta", "Ese test no existe.")
    if test["estado"] != "cerrado":
        return ("alerta", "Ese test no está cerrado.")
    if len(partes) < 3:
        return ("nada",)
    accion = partes[2]

    if accion == "menu":
        return ("menu", test)

    if accion in ("f", "s") and len(partes) == 4 and partes[3].isdigit():
        tipo = "falladas" if accion == "f" else "sin responder"
        posicion = int(partes[3])
        if posicion == 0:  # la primera de ese tipo (la pide el resumen)
            posiciones = posiciones_tipo(conn, test_id, tipo)
            if not posiciones:
                return ("alerta", f"No hay preguntas {tipo} en ese test.")
            posicion = posiciones[0]
        fila = pregunta_de_posicion(conn, test_id, posicion)
        if fila is None:
            return ("alerta", "Esa pregunta no existe.")
        if tipo == "falladas" and fila["acierto"] != 0:
            return ("alerta", "Esa pregunta no está fallada.")
        if tipo == "sin responder" and fila["elegida"] is not None:
            return ("alerta", "Esa pregunta estaba respondida.")
        return ("pregunta", fila, tipo, siguiente_tipo(conn, test_id, tipo, posicion))

    if accion == "d" and len(partes) == 4 and partes[3].isdigit():
        return ("desfasada", int(partes[3]))

    return ("nada",)


async def on_callback_repaso(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Botones del repaso: resumen, fallos uno a uno, sin responder y desfasar."""
    ajustes: Ajustes = context.application.bot_data["ajustes"]
    chat_id = update.effective_chat.id
    if chat_id != ajustes.chat_id:
        log.warning("Callback ignorado de chat no autorizado: %s", chat_id)
        return
    query = update.callback_query
    partes = (query.data or "").split(":")
    if not partes or partes[0] != "p" or len(partes) < 3:
        await query.answer()
        return
    try:
        test_id = int(partes[1])
    except ValueError:
        await query.answer()
        return

    with conexion(ajustes.db_path) as conn:
        plan = _planificar_repaso(conn, test_id, partes)

    tipo_plan = plan[0]
    if tipo_plan == "nada":
        await query.answer()
        return
    if tipo_plan == "alerta":
        await query.answer(plan[1], show_alert=True)
        return
    if tipo_plan == "desfasada":
        pid = plan[1]
        with conexion(ajustes.db_path) as conn:
            ok = marcar_desfasada(conn, pid)
        await query.answer(
            f"Pregunta #{pid} desfasada." if ok else f"Pregunta #{pid} ya estaba desfasada."
        )
        await _editar_markup(query, None)
        return

    # Resumen o siguiente pregunta: se quitan los botones del mensaje anterior.
    await query.answer()
    await _editar_markup(query, None)
    if tipo_plan == "menu":
        await context.bot.send_message(
            chat_id,
            texto_resultado(plan[1]),
            parse_mode="HTML",
            reply_markup=teclado_resultado(plan[1]),
        )
        return
    _, fila, tipo, siguiente = plan
    await enviar_repaso(context, chat_id, ajustes, fila, tipo, siguiente)


async def _editar_markup(query, markup) -> None:
    try:
        await query.edit_message_reply_markup(reply_markup=markup)
    except TelegramError:
        log.debug("No se pudo actualizar el teclado del mensaje", exc_info=True)


async def on_callback_examen(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Botones del test: responder, saltar, rejilla de saltadas y navegación."""
    ajustes: Ajustes = context.application.bot_data["ajustes"]
    chat_id = update.effective_chat.id
    if chat_id != ajustes.chat_id:
        log.warning("Callback ignorado de chat no autorizado: %s", chat_id)
        return
    query = update.callback_query
    partes = (query.data or "").split(":")
    if not partes or partes[0] != "t" or len(partes) < 3:
        await query.answer()
        return
    try:
        test_id = int(partes[1])
        # Toda la BD se resuelve sin awaits: la transacción no se mantiene
        # abierta mientras Telegram confirma la pulsación. Aquí se decide
        # también si el test sigue activo (cerrado/pausado/vencido → alerta).
        with conexion(ajustes.db_path) as conn:
            plan = _planificar_examen(conn, test_id, partes)
    except ValueError:
        plan = ("nada",)

    tipo = plan[0]
    if tipo == "nada":
        await query.answer()
        return
    if tipo == "alerta":
        await query.answer(plan[1], show_alert=True)
        return
    if tipo == "markup":
        await query.answer()
        await _editar_markup(query, plan[1])
        return

    # Avanzar, ir o volver a las saltadas: primero se quitan los botones.
    await query.answer()
    await _editar_markup(query, None)
    if tipo == "avanzar":
        siguiente, cerrado = plan[1], plan[2]
        if cerrado is not None:
            await enviar_cierre(context.bot, chat_id, cerrado)
            programar_vuelco(context, f"cierre_{cerrado['id']}")
        elif siguiente is not None:
            await enviar_pregunta_test(
                context, chat_id, ajustes, test_id, siguiente
            )
    elif tipo == "ir":
        await enviar_pregunta_test(context, chat_id, ajustes, test_id, plan[1])
    elif tipo == "saltadas_fin":
        await context.bot.send_message(
            chat_id,
            "⏳ No quedan más preguntas directas. Vuelve a las saltadas:",
            reply_markup=teclado_saltadas(test_id, plan[1]),
        )


def _planificar_examen(conn, test_id: int, partes: list[str]) -> tuple:
    """Decide qué hace una pulsación, solo con BD (sin awaits).

    Devuelve ("alerta", texto) | ("markup", teclado) | ("avanzar", sig, cerrado)
    | ("ir", posicion) | ("saltadas_fin", posiciones) | ("nada",).

    Un test que no está activo (cerrado, pausado o vencido) rechaza cualquier
    botón: el reloj y el cierre son responsabilidad del dueño del test.
    """
    test = obtener_test(conn, test_id)
    if test is None:
        return ("alerta", "Ese test no existe.")
    if test["estado"] != "activo":
        return ("alerta", "El test ya no está activo.")
    if comprobar_vencido(conn, test) is not None:
        return ("alerta", "⏰ Se acabó el tiempo del test.")

    accion = partes[2]
    if accion == "r" and len(partes) == 5 and partes[4] in ("a", "b", "c"):
        posicion, letra = int(partes[3]), partes[4]
        if responder(conn, test_id, posicion, letra) is None:
            return ("alerta", "Esa pregunta ya estaba respondida.")
        siguiente = siguiente_sin_responder(conn, test_id, posicion)
        cerrado = cerrar_test(conn, test_id) if siguiente is None else None
        return ("avanzar", siguiente, cerrado)

    if accion == "saltar" and len(partes) == 4:
        posicion = int(partes[3])
        tp = pregunta_de_posicion(conn, test_id, posicion)
        if tp is None:
            return ("alerta", "Esa pregunta no existe.")
        if tp["elegida"] is not None:
            return ("alerta", "Esa pregunta ya estaba respondida.")
        marcar_saltada(conn, test_id, posicion)
        siguiente = siguiente_sin_responder(
            conn, test_id, posicion, excluir=posicion
        )
        if siguiente is None:
            # Solo quedan las saltadas: se invitan a volver a ellas.
            return ("saltadas_fin", posiciones_saltadas(conn, test_id))
        return ("avanzar", siguiente, None)

    if accion == "saltadas" and len(partes) == 4:
        posicion = int(partes[3])
        visibles = [p for p in posiciones_saltadas(conn, test_id) if p != posicion]
        if not visibles:
            return ("alerta", "No hay preguntas saltadas.")
        return ("markup", teclado_saltadas(test_id, visibles, posicion))

    if accion == "restaurar" and len(partes) == 4:
        posicion = int(partes[3])
        tp = pregunta_de_posicion(conn, test_id, posicion)
        if tp is None:
            return ("alerta", "Esa pregunta no existe.")
        if tp["elegida"] is not None:
            return ("markup", None)
        saltadas = [p for p in posiciones_saltadas(conn, test_id) if p != posicion]
        return ("markup", teclado_test(test_id, posicion, len(saltadas)))

    if accion == "ir" and len(partes) == 4:
        posicion = int(partes[3])
        tp = pregunta_de_posicion(conn, test_id, posicion)
        if tp is None:
            return ("alerta", "Esa pregunta no existe.")
        if tp["elegida"] is not None:
            return ("alerta", "Esa pregunta ya estaba respondida.")
        return ("ir", posicion)

    return ("nada",)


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
