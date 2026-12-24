"""Selección de preguntas y registro de respuestas.

Prioridad del test: hasta 10 falladas o en repaso, el resto nuevas y, si
faltan, las vistas hace más tiempo (`elegir_para_examen`). Las respuestas se
guardan una vez por pregunta y test.
"""

import sqlite3

from .config import ACTIVA, DESFASADA, IMAGEN_PENDIENTE

# Objetivo de repaso diario que da sentido a /stats: 4 tests de 30.
OBJETIVO_DIARIO = 120


def marcar_desfasada(conn: sqlite3.Connection, pregunta_id: int) -> bool:
    """Marca una pregunta como desfasada (activa = 0) desde el bot o la CLI."""
    cur = conn.execute(
        "UPDATE preguntas SET activa = ? WHERE id = ? AND activa IN (?, ?)",
        (DESFASADA, pregunta_id, ACTIVA, IMAGEN_PENDIENTE),
    )
    return cur.rowcount == 1


_SQL_EXAMEN = """
FROM preguntas p
JOIN estadisticas v ON v.id = p.id
WHERE p.activa = 1
"""


def elegir_para_examen(
    conn: sqlite3.Connection, *, limite: int = 30, max_repaso: int = 10
) -> list[sqlite3.Row]:
    """Elige las preguntas de un test sin repetir.

    - hasta `max_repaso` falladas o en repaso (las menos vistas primero),
    - el resto nuevas (las más recientes primero),
    - si faltan, completa con las vistas hace más tiempo.

    Los tres grupos son disjuntos (cada pregunta tiene un solo estado en la
    vista), así que no puede salir dos veces.
    """
    elegidas: list[sqlite3.Row] = []

    repaso = conn.execute(
        "SELECT p.*, v.estado, v.ultima_vez_utc " + _SQL_EXAMEN
        + " AND v.estado IN ('fallada', 'en repaso')"
        + " ORDER BY COALESCE(v.ultima_vez_utc, '') ASC, p.id DESC LIMIT ?",
        (max_repaso,),
    ).fetchall()
    elegidas.extend(repaso)

    if len(elegidas) < limite:
        nuevas = conn.execute(
            "SELECT p.*, v.estado, v.ultima_vez_utc " + _SQL_EXAMEN
            + " AND v.estado = 'nueva'"
            # Sin fecha (el juego vigente) antes que las fechadas: si no, la
            # semilla 2013-2018 se antepone a las preguntas actuales.
            + " ORDER BY (p.fecha_publicacion IS NULL) DESC,"
            + " p.fecha_publicacion DESC, p.id DESC LIMIT ?",
            (limite - len(elegidas),),
        ).fetchall()
        elegidas.extend(nuevas)

    if len(elegidas) < limite:
        excluidos = ",".join("?" for _ in elegidas)
        params = [fila["id"] for fila in elegidas]
        sql = "SELECT p.*, v.estado, v.ultima_vez_utc " + _SQL_EXAMEN
        if params:
            sql += f" AND p.id NOT IN ({excluidos})"
        sql += (
            " ORDER BY COALESCE(v.ultima_vez_utc, '') ASC, p.id DESC LIMIT ?"
        )
        resto = conn.execute(sql, params + [limite - len(elegidas)]).fetchall()
        elegidas.extend(resto)

    return elegidas


def registrar_respuesta(
    conn: sqlite3.Connection,
    pregunta_id: int,
    elegida: str,
    dia: str,
    test_id: int,
    *,
    requerir_activa: bool = True,
) -> tuple[int, sqlite3.Row] | None:
    """Guarda la respuesta y devuelve (acierto, pregunta).

    None si la pregunta no existe, ya está respondida **en este test** o (si se
    pide) está inactiva: una sola respuesta por pregunta y test, la doble
    pulsación no añade nada. `requerir_activa=False` sirve para responder
    dentro de un test abierto aunque la pregunta se haya desfasado después de
    seleccionarla. El historial se conserva con `dia` (Europe/Madrid).
    """
    if elegida not in ("a", "b", "c"):
        raise ValueError("elegida debe ser a, b o c")
    if requerir_activa:
        fila = conn.execute(
            "SELECT * FROM preguntas WHERE id = ? AND activa = 1", (pregunta_id,)
        ).fetchone()
    else:
        fila = conn.execute(
            "SELECT * FROM preguntas WHERE id = ?", (pregunta_id,)
        ).fetchone()
    if fila is None:
        return None
    ya = conn.execute(
        "SELECT 1 FROM respuestas WHERE test_id = ? AND pregunta_id = ?",
        (test_id, pregunta_id),
    ).fetchone()
    if ya:
        return None
    acierto = 1 if elegida == fila["correcta"] else 0
    conn.execute(
        "INSERT INTO respuestas (pregunta_id, elegida, acierto, dia, test_id) "
        "VALUES (?, ?, ?, ?, ?)",
        (pregunta_id, elegida, acierto, dia, test_id),
    )
    return acierto, fila
