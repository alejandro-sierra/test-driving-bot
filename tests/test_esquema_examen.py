"""Esquema del modo examen: tests, test_preguntas y test_id en respuestas."""

import sqlite3

import pytest

from dgt_bot.config import ROOT
from dgt_bot.db import conexion, inicializar, insertar_pregunta

RUTA_REAL = ROOT / "data" / "dgt.db"


def _add(conn, enunciado):
    insertar_pregunta(
        conn,
        enunciado=enunciado,
        opcion_a="A",
        opcion_b="B",
        opcion_c="C",
        correcta="b",
        fuente_url="https://example.org/test",
    )


def _crear_test(conn, estado="activo") -> int:
    cur = conn.execute(
        "INSERT INTO tests (estado, creado_en) VALUES (?, '2026-12-24 10:00:00')",
        (estado,),
    )
    return cur.lastrowid


def test_tablas_y_columnas_existentes_en_base_nueva(tmp_path):
    db = tmp_path / "nueva.db"
    inicializar(db)
    with conexion(db) as conn:
        tablas = {
            fila[0]
            for fila in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert {"tests", "test_preguntas"} <= tablas
        columnas = {
            fila["name"] for fila in conn.execute("PRAGMA table_info(respuestas)")
        }
        assert "test_id" in columnas
        # El estado inicial de un test es activo y dura 30 minutos.
        tid = _crear_test(conn)
        test = conn.execute("SELECT * FROM tests WHERE id = ?", (tid,)).fetchone()
        assert test["estado"] == "activo"
        assert test["duracion_s"] == 1800
        assert test["aviso_15"] == 0 and test["aviso_5"] == 0 and test["aviso_1"] == 0
        assert test["resultado"] is None


def test_una_respuesta_por_pregunta_y_test(tmp_path):
    db = tmp_path / "nueva.db"
    inicializar(db)
    with conexion(db) as conn:
        _add(conn, "pregunta")
        pid = conn.execute("SELECT id FROM preguntas").fetchone()[0]
        tid = _crear_test(conn)
        conn.execute(
            "INSERT INTO respuestas (pregunta_id, elegida, acierto, dia, test_id) "
            "VALUES (?, 'a', 1, '2026-12-24', ?)",
            (pid, tid),
        )
        # La misma pregunta en el mismo test: rechazada por el índice único.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO respuestas (pregunta_id, elegida, acierto, dia, test_id) "
                "VALUES (?, 'b', 0, '2026-12-24', ?)",
                (pid, tid),
            )
        # La misma pregunta en OTRO test: permitida (una por pregunta y test).
        otro = _crear_test(conn)
        conn.execute(
            "INSERT INTO respuestas (pregunta_id, elegida, acierto, dia, test_id) "
            "VALUES (?, 'b', 0, '2026-12-24', ?)",
            (pid, otro),
        )
        assert conn.execute("SELECT COUNT(*) FROM respuestas").fetchone()[0] == 2


def test_respuestas_previas_al_modo_examen_siguen_validas(tmp_path):
    """Las filas con test_id = NULL no chocan entre sí: el historial no se pierde."""
    db = tmp_path / "nueva.db"
    inicializar(db)
    with conexion(db) as conn:
        _add(conn, "pregunta")
        pid = conn.execute("SELECT id FROM preguntas").fetchone()[0]
        for dia in ("2026-12-23", "2026-12-24"):
            conn.execute(
                "INSERT INTO respuestas (pregunta_id, elegida, acierto, dia) "
                "VALUES (?, 'a', 1, ?)",
                (pid, dia),
            )
        assert conn.execute("SELECT COUNT(*) FROM respuestas").fetchone()[0] == 2


def test_no_repite_pregunta_dentro_del_mismo_test(tmp_path):
    db = tmp_path / "nueva.db"
    inicializar(db)
    with conexion(db) as conn:
        _add(conn, "pregunta")
        pid = conn.execute("SELECT id FROM preguntas").fetchone()[0]
        tid = _crear_test(conn)
        conn.execute(
            "INSERT INTO test_preguntas (test_id, pregunta_id, posicion) VALUES (?, ?, 1)",
            (tid, pid),
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO test_preguntas (test_id, pregunta_id, posicion) VALUES (?, ?, 2)",
                (tid, pid),
            )
        # En otro test, la misma pregunta se puede volver a incluir.
        otro = _crear_test(conn)
        conn.execute(
            "INSERT INTO test_preguntas (test_id, pregunta_id, posicion) VALUES (?, ?, 1)",
            (otro, pid),
        )


@pytest.mark.skipif(not RUTA_REAL.is_file(), reason="no hay data/dgt.db")
def test_esquema_del_examen_sobre_copia_de_la_base_actual(tmp_path):
    copia = tmp_path / "dgt.db"
    origen = sqlite3.connect(RUTA_REAL)
    with sqlite3.connect(copia) as destino:
        origen.backup(destino)
    origen.close()

    # Se reescena la base previa al modo examen (sin registrar la migración),
    # para que el test sirva tanto si la base real ya se inicializó como si no.
    with conexion(copia) as conn:
        conn.execute("DROP TABLE IF EXISTS schema_migrations")

    aplicadas = inicializar(copia)
    assert "002_modo_examen" in aplicadas

    with conexion(copia) as conn:
        tablas = {
            fila[0]
            for fila in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert {"tests", "test_preguntas"} <= tablas
        columnas = {
            fila["name"] for fila in conn.execute("PRAGMA table_info(respuestas)")
        }
        assert "test_id" in columnas
        # El índice único funciona con la columna recién añadida.
        pid = conn.execute("SELECT id FROM preguntas LIMIT 1").fetchone()[0]
        tid = _crear_test(conn)
        conn.execute(
            "INSERT INTO respuestas (pregunta_id, elegida, acierto, dia, test_id) "
            "VALUES (?, 'a', 1, '2026-12-24', ?)",
            (pid, tid),
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO respuestas (pregunta_id, elegida, acierto, dia, test_id) "
                "VALUES (?, 'b', 0, '2026-12-24', ?)",
                (pid, tid),
            )
    # Idempotente: la segunda pasada no vuelve a aplicar nada.
    assert inicializar(copia) == []
