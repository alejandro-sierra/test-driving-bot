"""Modo examen: un test de 30 preguntas en 30 minutos, sin corrección.

El estado vive en SQLite (`tests` y `test_preguntas`), así que sobrevive a
reinicios: el tiempo restante se deriva de `creado_en` y `pausa_total_s`.

Las respuestas se guardan tal cual y se pasa a la siguiente; la corrección
llega al cerrar, en el repaso.
"""

import html
import sqlite3
from datetime import datetime, timezone

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from .horario import ahora_utc, hoy
from .seleccion import elegir_para_examen, registrar_respuesta

LIMITE_PREGUNTAS = 30
DURACION_S = 30 * 60
MAX_ERRORES = 3  # con 3 errores o menos (fallos + sin responder) se aprueba
FORMATO_UTC = "%Y-%m-%d %H:%M:%S"


def _esc(texto) -> str:
    return html.escape(str(texto or ""))


def _utc(texto: str) -> datetime:
    return datetime.strptime(texto, FORMATO_UTC).replace(tzinfo=timezone.utc)


def transcurrido_s(test: sqlite3.Row, ahora: datetime | None = None) -> int:
    """Segundos desde el arranque del test, descontando las pausas."""
    ahora = ahora or datetime.now(timezone.utc)
    segundos = (ahora - _utc(test["creado_en"])).total_seconds() - test["pausa_total_s"]
    if test["estado"] == "pausado" and test["pausado_en"]:
        segundos -= (ahora - _utc(test["pausado_en"])).total_seconds()
    return max(0, int(segundos))


def restante_s(test: sqlite3.Row, ahora: datetime | None = None) -> int:
    """Segundos que quedan; <= 0 si el test está vencido."""
    return test["duracion_s"] - transcurrido_s(test, ahora)


# ---------------------------------------------------------------- estado


def test_abierto(conn: sqlite3.Connection) -> sqlite3.Row | None:
    """El test en curso (activo o pausado), si lo hay. Un solo test a la vez."""
    return conn.execute(
        "SELECT * FROM tests WHERE estado IN ('activo', 'pausado') "
        "ORDER BY id DESC LIMIT 1"
    ).fetchone()


def obtener_test(conn: sqlite3.Connection, test_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM tests WHERE id = ?", (test_id,)).fetchone()


def crear_test(
    conn: sqlite3.Connection, *, limite: int = LIMITE_PREGUNTAS, duracion_s: int = DURACION_S
) -> int:
    """Crea un test activo con sus preguntas; devuelve su id.

    Falla si ya hay un test abierto o si no hay preguntas suficientes.
    """
    if test_abierto(conn) is not None:
        raise ValueError("ya hay un test en curso")
    filas = elegir_para_examen(conn, limite=limite)
    if len(filas) < limite:
        raise ValueError(f"solo hay {len(filas)} preguntas activas disponibles")
    cur = conn.execute(
        "INSERT INTO tests (estado, creado_en, duracion_s) VALUES ('activo', ?, ?)",
        (ahora_utc(), duracion_s),
    )
    test_id = cur.lastrowid
    conn.executemany(
        "INSERT INTO test_preguntas (test_id, pregunta_id, posicion) VALUES (?, ?, ?)",
        [(test_id, fila["id"], i) for i, fila in enumerate(filas, 1)],
    )
    return test_id


# ------------------------------------------------------------ navegación


def pregunta_de_posicion(
    conn: sqlite3.Connection, test_id: int, posicion: int
) -> sqlite3.Row | None:
    """La pregunta de esa posición con su enunciado y la respuesta guardada."""
    return conn.execute(
        "SELECT tp.*, p.enunciado, p.opcion_a, p.opcion_b, p.opcion_c, p.correcta,"
        "       p.imagen_url, p.explicacion"
        "  FROM test_preguntas tp JOIN preguntas p ON p.id = tp.pregunta_id"
        " WHERE tp.test_id = ? AND tp.posicion = ?",
        (test_id, posicion),
    ).fetchone()


def posiciones_pendientes(conn: sqlite3.Connection, test_id: int) -> list[int]:
    """Posiciones sin responder, en orden."""
    return [
        fila[0]
        for fila in conn.execute(
            "SELECT posicion FROM test_preguntas"
            " WHERE test_id = ? AND elegida IS NULL ORDER BY posicion",
            (test_id,),
        )
    ]


def posiciones_saltadas(conn: sqlite3.Connection, test_id: int) -> list[int]:
    """Posiciones que el usuario saltó y siguen sin responder."""
    return [
        fila[0]
        for fila in conn.execute(
            "SELECT posicion FROM test_preguntas"
            " WHERE test_id = ? AND elegida IS NULL AND saltada = 1 ORDER BY posicion",
            (test_id,),
        )
    ]


def siguiente_sin_responder(
    conn: sqlite3.Connection, test_id: int, desde: int, *, excluir: int | None = None
) -> int | None:
    """Siguiente posición sin responder tras `desde`; si no queda, envuelve.

    `excluir` evita volver a la que se acaba de saltar. Devuelve None cuando no
    queda ninguna: el test está completado.
    """
    fila = conn.execute(
        "SELECT posicion FROM test_preguntas"
        " WHERE test_id = ? AND elegida IS NULL AND posicion > ?"
        " ORDER BY posicion LIMIT 1",
        (test_id, desde),
    ).fetchone()
    if fila is not None:
        return fila[0]
    sql = "SELECT posicion FROM test_preguntas WHERE test_id = ? AND elegida IS NULL"
    params: list = [test_id]
    if excluir is not None:
        sql += " AND posicion != ?"
        params.append(excluir)
    sql += " ORDER BY posicion LIMIT 1"
    fila = conn.execute(sql, params).fetchone()
    return fila[0] if fila else None


def responder(
    conn: sqlite3.Connection, test_id: int, posicion: int, letra: str
) -> tuple[int, sqlite3.Row] | None:
    """Guarda la respuesta (sin corrección) y devuelve (acierto, pregunta).

    None si la posición no existe o ya estaba respondida (doble pulsación).
    """
    tp = pregunta_de_posicion(conn, test_id, posicion)
    if tp is None or tp["elegida"] is not None:
        return None
    # En un test no se exige activa = 1: la selección ya la validó y desfasar
    # una pregunta a mitad de test no debe anular la respuesta del usuario.
    resultado = registrar_respuesta(
        conn, tp["pregunta_id"], letra, hoy(), test_id, requerir_activa=False
    )
    if resultado is None:
        return None
    acierto, fila = resultado
    conn.execute(
        "UPDATE test_preguntas SET elegida = ?, acierto = ?, respondida_en = ?,"
        "       saltada = 0"
        " WHERE test_id = ? AND posicion = ?",
        (letra, acierto, ahora_utc(), test_id, posicion),
    )
    return acierto, fila


def marcar_saltada(conn: sqlite3.Connection, test_id: int, posicion: int) -> None:
    conn.execute(
        "UPDATE test_preguntas SET saltada = 1"
        " WHERE test_id = ? AND posicion = ? AND elegida IS NULL",
        (test_id, posicion),
    )


# ------------------------------------------------------------ reloj y pausa

AVISO_MINUTOS = (15, 5, 1)


def pausar_test(conn: sqlite3.Connection, test_id: int) -> str | None:
    """Congela el tiempo del test; None si se pausó, o el motivo si no."""
    test = obtener_test(conn, test_id)
    if test is None:
        return "Ese test no existe."
    if test["estado"] == "pausado":
        return "El test ya está en pausa."
    if test["estado"] != "activo":
        return "El test ya está cerrado."
    conn.execute(
        "UPDATE tests SET estado = 'pausado', pausado_en = ?"
        " WHERE id = ? AND estado = 'activo'",
        (datetime.now(timezone.utc).strftime(FORMATO_UTC), test_id),
    )
    return None


def reanudar_test(conn: sqlite3.Connection, test_id: int) -> str | None:
    """Reanuda sumando la pausa al total; None si siguió, o el motivo si no."""
    test = obtener_test(conn, test_id)
    if test is None:
        return "Ese test no existe."
    if test["estado"] == "cerrado":
        return "El test ya está cerrado."
    if test["estado"] != "pausado":
        return "El test no está en pausa."
    pausado = _utc(test["pausado_en"]) if test["pausado_en"] else datetime.now(timezone.utc)
    pausa_s = max(0, int((datetime.now(timezone.utc) - pausado).total_seconds()))
    conn.execute(
        "UPDATE tests SET estado = 'activo', pausado_en = NULL,"
        " pausa_total_s = pausa_total_s + ?"
        " WHERE id = ? AND estado = 'pausado'",
        (pausa_s, test_id),
    )
    return None


def aviso_pendiente(
    test: sqlite3.Row, ahora: datetime | None = None
) -> tuple[int, list[int]] | None:
    """(minutos a anunciar, flags que toca marcar) si queda algún aviso sin enviar.

    Si el bot estuvo caído y se cruzan varios umbrales de golpe se anuncia solo
    el más urgente, pero se marcan todos: no se reenvían avisos viejos.
    """
    if test["estado"] != "activo":
        return None
    restante = restante_s(test, ahora)
    if restante <= 0:  # vencido: lo cierra el reloj, no un aviso
        return None
    cruzados = [m for m in AVISO_MINUTOS if restante <= m * 60]
    pendientes = [m for m in cruzados if not test[f"aviso_{m}"]]
    if not pendientes:
        return None
    return min(pendientes), cruzados


def marcar_avisos(conn: sqlite3.Connection, test_id: int, minutos: list[int]) -> None:
    if not minutos:
        return
    sets = ", ".join(f"aviso_{m} = 1" for m in minutos)
    conn.execute(f"UPDATE tests SET {sets} WHERE id = ?", (test_id,))


def evaluar_reloj(
    conn: sqlite3.Connection, ahora: datetime | None = None
) -> tuple | None:
    """Cierra un test vencido o devuelve el aviso que toca mandar.

    Devuelve ("cerrado", test) | ("aviso", test_id, minutos) | None. Sin test o
    con el test en pausa no hace nada (el tiempo está congelado). Es lo que
    llama el job del reloj cada pocos segundos y también el arranque, así que
    el tiempo sobrevive a un reinicio del bot.
    """
    test = test_abierto(conn)
    if test is None or test["estado"] == "pausado":
        return None
    cerrado = comprobar_vencido(conn, test, ahora)
    if cerrado is not None:
        return ("cerrado", cerrado)
    aviso = aviso_pendiente(test, ahora)
    if aviso is None:
        return None
    minutos, cruzados = aviso
    marcar_avisos(conn, test["id"], cruzados)
    return ("aviso", test["id"], minutos)


def comprobar_vencido(
    conn: sqlite3.Connection, test: sqlite3.Row, ahora: datetime | None = None
) -> sqlite3.Row | None:
    """Cierra el test si el tiempo se agotó; devuelve el test ya cerrado.

    None si sigue en pie (activo con tiempo, o pausado/cerrado). Así cualquier
    entrada al test —un botón, el reloj, un reinicio— cierra lo vencido.
    """
    if test["estado"] != "activo" or restante_s(test, ahora) > 0:
        return None
    return cerrar_test(conn, test["id"], ahora=ahora)


def cerrar_test(
    conn: sqlite3.Connection,
    test_id: int,
    *,
    ahora: datetime | None = None,
    terminado_manualmente: bool = False,
) -> sqlite3.Row | None:
    """Cierra el test, calcula contadores y clasifica el resultado.

    None si ya estaba cerrado. `terminado_manualmente` es `/terminar`: si queda
    algo sin responder el resultado es `incompleto`; el resto de cierres
    (tiempo agotado o las 30 respondidas) clasifican con los fallos.
    """
    test = obtener_test(conn, test_id)
    if test is None or test["estado"] == "cerrado":
        return None
    ahora = ahora or datetime.now(timezone.utc)
    conteo = conn.execute(
        "SELECT COALESCE(SUM(acierto = 1), 0) AS aciertos,"
        "       COALESCE(SUM(acierto = 0), 0) AS fallos,"
        "       COALESCE(SUM(elegida IS NULL), 0) AS sin_responder"
        "  FROM test_preguntas WHERE test_id = ?",
        (test_id,),
    ).fetchone()
    fallos, sin_responder = conteo["fallos"], conteo["sin_responder"]
    if terminado_manualmente and sin_responder:
        resultado = "incompleto"
    elif fallos + sin_responder <= MAX_ERRORES:
        resultado = "apto"
    else:
        resultado = "suspenso"
    conn.execute(
        "UPDATE tests SET estado = 'cerrado', cerrado_en = ?, aciertos = ?,"
        "       fallos = ?, sin_responder = ?, tiempo_s = ?, resultado = ?"
        " WHERE id = ? AND estado != 'cerrado'",
        (
            ahora.strftime(FORMATO_UTC),
            conteo["aciertos"],
            fallos,
            sin_responder,
            # El tiempo no puede exceder la duración: vencido = duración.
            min(transcurrido_s(test, ahora), test["duracion_s"]),
            resultado,
            test_id,
        ),
    )
    return obtener_test(conn, test_id)


# ------------------------------------------------------------ presentación


def texto_test(fila: sqlite3.Row, total: int) -> str:
    """Enunciado del test, sin corrección ni pista de la respuesta."""
    linea = (
        f"<b>🧪 Test · Pregunta {fila['posicion']}/{total}</b>\n"
        f"{_esc(fila['enunciado'])}\n\n"
        f"A) {_esc(fila['opcion_a'])}\n"
        f"B) {_esc(fila['opcion_b'])}\n"
        f"C) {_esc(fila['opcion_c'])}"
    )
    if fila["imagen_url"]:
        linea += f"\n\n🖼 Imagen: {_esc(fila['imagen_url'])}"
    return linea


def teclado_test(test_id: int, posicion: int, n_saltadas: int) -> InlineKeyboardMarkup:
    segunda_fila = [
        InlineKeyboardButton("⏭ Saltar", callback_data=f"t:{test_id}:saltar:{posicion}")
    ]
    if n_saltadas:
        segunda_fila.append(
            InlineKeyboardButton(
                f"↩ Saltadas ({n_saltadas})",
                callback_data=f"t:{test_id}:saltadas:{posicion}",
            )
        )
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("A", callback_data=f"t:{test_id}:r:{posicion}:a"),
                InlineKeyboardButton("B", callback_data=f"t:{test_id}:r:{posicion}:b"),
                InlineKeyboardButton("C", callback_data=f"t:{test_id}:r:{posicion}:c"),
            ],
            segunda_fila,
        ]
    )


def teclado_saltadas(
    test_id: int, posiciones: list[int], actual: int | None = None
) -> InlineKeyboardMarkup:
    """Rejilla para volver a una pregunta saltada; con 'actual', botón de vuelta."""
    botones = [
        InlineKeyboardButton(str(p), callback_data=f"t:{test_id}:ir:{p}")
        for p in posiciones
    ]
    filas = [botones[i : i + 5] for i in range(0, len(botones), 5)]
    if actual is not None:
        filas.append(
            [
                InlineKeyboardButton(
                    f"⬅️ Volver a la {actual}",
                    callback_data=f"t:{test_id}:restaurar:{actual}",
                )
            ]
        )
    return InlineKeyboardMarkup(filas)


# ----------------------------------------------------------------- repaso

TIPOS_REPASO = ("falladas", "sin responder")


def posiciones_tipo(
    conn: sqlite3.Connection, test_id: int, tipo: str
) -> list[int]:
    """Posiciones del test de ese tipo, en orden."""
    condicion = "acierto = 0" if tipo == "falladas" else "elegida IS NULL"
    return [
        fila[0]
        for fila in conn.execute(
            "SELECT posicion FROM test_preguntas"
            f" WHERE test_id = ? AND {condicion} ORDER BY posicion",
            (test_id,),
        )
    ]


def siguiente_tipo(
    conn: sqlite3.Connection, test_id: int, tipo: str, desde: int
) -> int | None:
    """Siguiente posición de ese tipo tras `desde`; None si es la última."""
    condicion = "acierto = 0" if tipo == "falladas" else "elegida IS NULL"
    fila = conn.execute(
        "SELECT posicion FROM test_preguntas"
        f" WHERE test_id = ? AND {condicion} AND posicion > ?"
        " ORDER BY posicion LIMIT 1",
        (test_id, desde),
    ).fetchone()
    return fila[0] if fila else None


def ultimo_test_cerrado(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM tests WHERE estado = 'cerrado' ORDER BY id DESC LIMIT 1"
    ).fetchone()


def texto_resultado(test: sqlite3.Row) -> str:
    """Resumen del test cerrado: resultado, contadores y tiempo."""
    etiquetas = {
        "apto": "🏅 APTO",
        "suspenso": "❌ SUSPENSO",
        "incompleto": "⏸ Incompleto",
    }
    etiqueta = etiquetas.get(test["resultado"], "Sin clasificar")
    minutos, segundos = divmod(test["tiempo_s"] or 0, 60)
    return (
        f"📋 Test #{test['id']} · <b>{etiqueta}</b>\n"
        f"✔️ {test['aciertos']} aciertos · ❌ {test['fallos']} fallos · "
        f"⏸ {test['sin_responder']} sin responder\n"
        f"⏱ {minutos} min {segundos} s"
    )


def texto_repaso(fila: sqlite3.Row, tipo: str) -> str:
    """Pregunta en el repaso: mi respuesta, la correcta y la explicación."""
    titulo = "❌ Fallada" if tipo == "falladas" else "⏸ Sin responder"
    lineas = [
        f"<b>{titulo} · Pregunta {fila['posicion']}</b>",
        _esc(fila["enunciado"]),
        "",
        f"A) {_esc(fila['opcion_a'])}",
        f"B) {_esc(fila['opcion_b'])}",
        f"C) {_esc(fila['opcion_c'])}",
        "",
        f"🙋 Mi respuesta: {fila['elegida'].upper() if fila['elegida'] else '—'}",
        f"✅ Correcta: {fila['correcta'].upper()}"
        f" — {_esc(fila['opcion_' + fila['correcta']])}",
    ]
    if fila["explicacion"]:
        lineas.append(f"\n📖 {_esc(fila['explicacion'])}")
    if fila["imagen_url"]:
        lineas.append(f"\n🖼 Imagen: {_esc(fila['imagen_url'])}")
    return "\n".join(lineas)


def teclado_repaso(
    test_id: int, fila: sqlite3.Row, tipo: str, siguiente: int | None
) -> InlineKeyboardMarkup:
    """Siguiente del mismo tipo, marcar desfasada o volver al resumen."""
    cod = "f" if tipo == "falladas" else "s"
    if siguiente is not None:
        primero = InlineKeyboardButton(
            "➡️ Siguiente", callback_data=f"p:{test_id}:{cod}:{siguiente}"
        )
    else:
        primero = InlineKeyboardButton(
            "⬅️ Resumen", callback_data=f"p:{test_id}:menu"
        )
    return InlineKeyboardMarkup(
        [
            [primero],
            [
                InlineKeyboardButton(
                    "⛔ Desfasada", callback_data=f"p:{test_id}:d:{fila['pregunta_id']}"
                )
            ],
        ]
    )


def teclado_resultado(test: sqlite3.Row) -> InlineKeyboardMarkup | None:
    """Botones del resumen: revisar fallos y, aparte, las sin responder."""
    filas = []
    for tipo, etiqueta, contador, cod in (
        ("falladas", "🔁 Revisar fallos", test["fallos"], "f"),
        ("sin responder", "⏸ Sin responder", test["sin_responder"], "s"),
    ):
        if contador:
            # Posición 0 = la primera de ese tipo (la elige el handler).
            filas.append(
                [
                    InlineKeyboardButton(
                        f"{etiqueta} ({contador})",
                        callback_data=f"p:{test['id']}:{cod}:0",
                    )
                ]
            )
    return InlineKeyboardMarkup(filas) if filas else None


