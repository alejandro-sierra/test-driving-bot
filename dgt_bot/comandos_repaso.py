"""Comandos y botones del repaso: /repaso, fallos uno a uno y sin responder."""

import logging

from telegram import Update
from telegram.ext import ContextTypes

from .ajustes import Ajustes
from .db import conexion
from .envio import editar_markup, enviar_html
from .examen import (
    obtener_test,
    posiciones_tipo,
    pregunta_de_posicion,
    siguiente_tipo,
    teclado_repaso,
    teclado_resultado,
    texto_repaso,
    texto_resultado,
    ultimo_test_cerrado,
)
from .seleccion import marcar_desfasada

log = logging.getLogger(__name__)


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


async def enviar_repaso(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    ajustes: Ajustes,
    fila,
    tipo: str,
    siguiente: int | None,
) -> None:
    """Manda una pregunta del repaso: mi respuesta, la correcta y la explicación."""
    await enviar_html(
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
        await editar_markup(query, None)
        return

    # Resumen o siguiente pregunta: se quitan los botones del mensaje anterior.
    await query.answer()
    await editar_markup(query, None)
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
