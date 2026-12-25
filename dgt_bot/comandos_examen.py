"""Comandos y botones del test en curso: /test, /pausar, /reanudar, /terminar.

La lógica pura (crear, responder, saltar, reloj) vive en `examen.py`; aquí
solo se traduce en mensajes y teclados. Los cierres avisan a `tareas` para
volar a Sheets sin bloquear el chat.
"""

import logging

from telegram import Update
from telegram.ext import ContextTypes

from .ajustes import Ajustes
from .config import DESFASADA, IMAGEN_PENDIENTE
from .db import conexion, estado_imagenes
from .envio import editar_markup, enviar_cierre, enviar_html
from .examen import (
    LIMITE_PREGUNTAS,
    cerrar_test,
    comprobar_vencido,
    crear_test,
    marcar_saltada,
    obtener_test,
    pausar_test,
    posiciones_pendientes,
    posiciones_saltadas,
    pregunta_de_posicion,
    reanudar_test,
    responder,
    restante_s,
    siguiente_sin_responder,
    teclado_saltadas,
    teclado_test,
    test_abierto,
    texto_test,
)
from .tareas import programar_vuelco

log = logging.getLogger(__name__)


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
    mensaje = await enviar_html(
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
        await editar_markup(query, plan[1])
        return

    # Avanzar, ir o volver a las saltadas: primero se quitan los botones.
    await query.answer()
    await editar_markup(query, None)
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
