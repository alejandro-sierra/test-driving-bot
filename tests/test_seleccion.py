"""Desfasar preguntas y registrar respuestas dentro de un test."""

import pytest

from dgt_bot.config import ACTIVA, DESFASADA, IMAGEN_PENDIENTE
from dgt_bot.db import conexion, inicializar, insertar_pregunta
from dgt_bot.seleccion import marcar_desfasada, registrar_respuesta

DIA = "2026-12-24"


def _add(conn, enunciado, activa=ACTIVA):
    insertar_pregunta(
        conn,
        enunciado=enunciado,
        opcion_a="A",
        opcion_b="B",
        opcion_c="C",
        correcta="b",
        fuente_url="https://example.org/test",
        activa=activa,
    )


def _pid(conn, enunciado):
    return conn.execute(
        "SELECT id FROM preguntas WHERE enunciado = ?", (enunciado,)
    ).fetchone()[0]


def _nuevo_test(conn):
    """Crea una fila en `tests` (las respuestas la referencian por FK)."""
    cur = conn.execute(
        "INSERT INTO tests (estado, creado_en, duracion_s) "
        "VALUES ('cerrado', '2026-12-24 10:00:00', 1800)"
    )
    return cur.lastrowid


def test_marcar_desfasada(tmp_path):
    db = tmp_path / "t.db"
    inicializar(db)
    with conexion(db) as conn:
        _add(conn, "activa")
        _add(conn, "pendiente", activa=IMAGEN_PENDIENTE)
        _add(conn, "ya desfasada", activa=DESFASADA)

        assert marcar_desfasada(conn, _pid(conn, "activa"))
        assert marcar_desfasada(conn, _pid(conn, "pendiente"))
        # Ya desfasada no se toca dos veces.
        assert not marcar_desfasada(conn, _pid(conn, "ya desfasada"))
        # Tampoco una que no existe.
        assert not marcar_desfasada(conn, 999999)

        estados = dict(
            conn.execute("SELECT enunciado, activa FROM preguntas").fetchall()
        )
        assert estados == {
            "activa": DESFASADA,
            "pendiente": DESFASADA,
            "ya desfasada": DESFASADA,
        }


def test_registrar_respuesta_es_una_vez_por_pregunta_y_test(tmp_path):
    db = tmp_path / "t.db"
    inicializar(db)
    with conexion(db) as conn:
        _add(conn, "pregunta")
        pid = _pid(conn, "pregunta")
        t1, t2, t3 = (_nuevo_test(conn) for _ in range(3))

        resultado = registrar_respuesta(conn, pid, "b", DIA, test_id=t1)
        assert resultado is not None
        assert resultado[0] == 1  # 'b' es la correcta

        # En el mismo test no se repite (doble pulsación).
        assert registrar_respuesta(conn, pid, "a", DIA, test_id=t1) is None
        # En otro test sí.
        assert registrar_respuesta(conn, pid, "a", DIA, test_id=t2) is not None

        filas = conn.execute(
            "SELECT test_id, elegida, acierto FROM respuestas ORDER BY id"
        ).fetchall()
        assert [(f["test_id"], f["elegida"], f["acierto"]) for f in filas] == [
            (t1, "b", 1),
            (t2, "a", 0),
        ]

        # La letra tiene que existir.
        with pytest.raises(ValueError, match="a, b o c"):
            registrar_respuesta(conn, pid, "z", DIA, test_id=t3)


def test_registrar_respuesta_respeta_que_activa_esta(tmp_path):
    db = tmp_path / "t.db"
    inicializar(db)
    with conexion(db) as conn:
        _add(conn, "pendiente", activa=IMAGEN_PENDIENTE)
        pid = _pid(conn, "pendiente")
        tid = _nuevo_test(conn)

        # Por defecto solo se aceptan activas…
        assert registrar_respuesta(conn, pid, "b", DIA, test_id=tid) is None
        # …pero dentro de un test ya empezado, sí.
        assert (
            registrar_respuesta(
                conn, pid, "b", DIA, test_id=tid, requerir_activa=False
            )
            is not None
        )
        # Pregunta inexistente.
        assert registrar_respuesta(conn, 999999, "b", DIA, test_id=tid) is None
