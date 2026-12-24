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
    conn: sqlite3.Connection, test_id: int, *, ahora: datetime | None = None
) -> sqlite3.Row | None:
    """Cierra el test y calcula sus contadores. None si ya estaba cerrado."""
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
    conn.execute(
        "UPDATE tests SET estado = 'cerrado', cerrado_en = ?, aciertos = ?,"
        "       fallos = ?, sin_responder = ?, tiempo_s = ?"
        " WHERE id = ? AND estado != 'cerrado'",
        (
            ahora.strftime(FORMATO_UTC),
            conteo["aciertos"],
            conteo["fallos"],
            conteo["sin_responder"],
            # El tiempo no puede exceder la duración: vencido = duración.
            min(transcurrido_s(test, ahora), test["duracion_s"]),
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


