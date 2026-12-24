"""Selección de preguntas y progreso diario (Fase 2).

Prioridad: nuevas (fecha_publicacion DESC), falladas (última respuesta incorrecta),
y después las que llevan más tiempo sin verse. Se evita repetir en el mismo día
mientras queden otras activas.
"""

import sqlite3

from .config import ACTIVA, DESFASADA, IMAGEN_PENDIENTE

OBJETIVO_DIARIO = 120
BLOQUE = 30
NUM_BLOQUES = OBJETIVO_DIARIO // BLOQUE

_SQL_BASE = """
SELECT p.*, u.respondida_en AS ultima_vez, u.acierto AS ultimo_acierto
FROM preguntas p
LEFT JOIN (
  SELECT r.* FROM respuestas r
  JOIN (SELECT pregunta_id, MAX(id) AS max_id FROM respuestas GROUP BY pregunta_id) m
    ON r.id = m.max_id
) u ON u.pregunta_id = p.id
WHERE p.activa = ?
"""


def siguiente_pregunta(
    conn: sqlite3.Connection,
    dia: str,
    *,
    sin_repetir_hoy: bool = True,
    excluir_id: int | None = None,
) -> sqlite3.Row | None:
    sql = _SQL_BASE
    params: list = [ACTIVA]
    if sin_repetir_hoy:
        sql += """ AND NOT EXISTS (
          SELECT 1 FROM respuestas r2
          WHERE r2.pregunta_id = p.id AND r2.dia = ?
        )"""
        params.append(dia)
    if excluir_id is not None:
        sql += " AND p.id != ?"
        params.append(excluir_id)
    sql += """
    ORDER BY
      CASE WHEN u.id IS NULL THEN 0 WHEN u.acierto = 0 THEN 1 ELSE 2 END,
      CASE WHEN u.id IS NULL THEN p.fecha_publicacion END DESC,
      CASE WHEN u.acierto = 0 THEN u.respondida_en END DESC,
      COALESCE(u.respondida_en, '') ASC,
      p.id DESC
    LIMIT 1
    """
    return conn.execute(sql, params).fetchone()


def elegir_pregunta(conn: sqlite3.Connection, dia: str, *, ultimo_id: int | None = None) -> sqlite3.Row | None:
    """Elige sin repetir hoy; si no quedan otras, permite repetir (pero no la última)."""
    fila = siguiente_pregunta(conn, dia, sin_repetir_hoy=True, excluir_id=ultimo_id)
    if fila is not None:
        return fila
    return siguiente_pregunta(conn, dia, sin_repetir_hoy=False, excluir_id=ultimo_id)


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
            + " ORDER BY p.fecha_publicacion DESC, p.id DESC LIMIT ?",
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
    test_id: int | None = None,
    *,
    requerir_activa: bool = True,
) -> tuple[int, sqlite3.Row] | None:
    """Guarda la respuesta y devuelve (acierto, pregunta).

    None si la pregunta no existe, ya está respondida en este ámbito o (si se
    pide) está inactiva. El ámbito es **una respuesta por pregunta y test**:
    con `test_id` se comprueba ese test; sin él, el día (camino previo al modo
    examen). `requerir_activa=False` sirve para responder dentro de un test
    abierto aunque la pregunta se haya desfasado después de seleccionarla.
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
    if test_id is not None:
        ya = conn.execute(
            "SELECT 1 FROM respuestas WHERE test_id = ? AND pregunta_id = ?",
            (test_id, pregunta_id),
        ).fetchone()
    else:
        ya = conn.execute(
            "SELECT 1 FROM respuestas WHERE pregunta_id = ? AND dia = ?",
            (pregunta_id, dia),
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


def progreso_diario(conn: sqlite3.Connection, dia: str) -> dict:
    total = conn.execute(
        "SELECT COUNT(*) FROM respuestas WHERE dia = ?", (dia,)
    ).fetchone()[0]
    aciertos = conn.execute(
        "SELECT COUNT(*) FROM respuestas WHERE dia = ? AND acierto = 1", (dia,)
    ).fetchone()[0]
    bloques = conn.execute(
        "SELECT rn / ? AS n, COUNT(*) AS total, SUM(acierto) AS aciertos "
        "FROM (SELECT acierto, ROW_NUMBER() OVER (ORDER BY id) - 1 AS rn "
        "      FROM respuestas WHERE dia = ?) "
        "GROUP BY n ORDER BY n",
        (BLOQUE, dia),
    ).fetchall()
    return {
        "dia": dia,
        "respondidas": total,
        "aciertos": aciertos,
        "fallos": total - aciertos,
        "objetivo": OBJETIVO_DIARIO,
        "bloque_actual": min(NUM_BLOQUES, total // BLOQUE + 1),
        "num_bloques": NUM_BLOQUES,
        "bloques": [
            {"num": b["n"] + 1, "total": b["total"], "aciertos": b["aciertos"]}
            for b in bloques
        ],
    }
