import sqlite3

import pytest

from dgt_bot.config import ROOT
from dgt_bot.db import conexion, inicializar, insertar_pregunta

RUTA_REAL = ROOT / "data" / "dgt.db"

# Definición antigua de la vista (solo activa = 1), la que trae la base previa.
VISTA_ANTIGUA = """
CREATE VIEW estadisticas AS
SELECT p.id, p.enunciado, p.fuente_url, p.fecha_publicacion, 0 AS veces,
  0 AS aciertos, 0 AS fallos, NULL AS pct_acierto, NULL AS ultimo_acierto,
  NULL AS ultima_vez_utc, 0 AS racha, 'nueva' AS estado
FROM preguntas p WHERE p.activa = 1
"""


def _sql_vista(db) -> str:
    with conexion(db) as conn:
        fila = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'view' AND name = 'estadisticas'"
        ).fetchone()
    assert fila is not None, "la vista estadisticas no existe"
    return fila[0]


def _add(conn, enunciado, activa=1):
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


def test_base_nueva_registra_las_migraciones_sin_ejecutarlas(tmp_path):
    db = tmp_path / "nueva.db"
    aplicadas = inicializar(db)
    assert aplicadas == []  # el esquema ya trae el estado final
    with conexion(db) as conn:
        registradas = {
            fila[0] for fila in conn.execute("SELECT version FROM schema_migrations")
        }
    assert registradas == {
        "000_explicacion",
        "001_recrear_vista_estadisticas",
        "002_modo_examen",
        "003_preguntas_saltadas",
    }
    # segunda pasada: no hay nada pendiente
    assert inicializar(db) == []


def test_vista_nueva_incluye_desfasadas_con_historial_y_su_estado(tmp_path):
    db = tmp_path / "nueva.db"
    inicializar(db)
    with conexion(db) as conn:
        _add(conn, "activa sin historial")
        _add(conn, "desfasada con historial", activa=0)
        _add(conn, "pendiente sin historial", activa=2)
        _add(conn, "desfasada sin historial", activa=0)
        ids = {
            fila["enunciado"]: fila["id"]
            for fila in conn.execute("SELECT id, enunciado FROM preguntas")
        }
        conn.execute(
            "INSERT INTO respuestas (pregunta_id, elegida, acierto, dia) "
            "VALUES (?, 'a', 0, '2026-12-24')",
            (ids["desfasada con historial"],),
        )
        filas = {
            fila["id"]: fila
            for fila in conn.execute("SELECT * FROM estadisticas")
        }

    assert set(filas) == {ids["activa sin historial"], ids["desfasada con historial"]}
    assert filas[ids["activa sin historial"]]["estado"] == "nueva"
    assert filas[ids["desfasada con historial"]]["estado"] == "desfasada"
    assert filas[ids["desfasada con historial"]]["fallos"] == 1


def test_migracion_de_vista_es_idempotente_y_no_desajusta(tmp_path):
    """La vista migrada debe ser idéntica, texto incluido, a la de una base nueva."""
    nueva = tmp_path / "nueva.db"
    inicializar(nueva)

    migrada = tmp_path / "migrada.db"
    inicializar(migrada)
    # Se recrea el escenario previo: vista con la definición antigua y sin registrar.
    with conexion(migrada) as conn:
        conn.execute("DROP VIEW IF EXISTS estadisticas")
        conn.execute(VISTA_ANTIGUA)
        conn.execute("DELETE FROM schema_migrations WHERE version = ?", ("001_recrear_vista_estadisticas",))

    aplicadas = inicializar(migrada)
    assert aplicadas == ["001_recrear_vista_estadisticas"]
    assert inicializar(migrada) == []
    assert _sql_vista(migrada) == _sql_vista(nueva)


@pytest.mark.skipif(not RUTA_REAL.is_file(), reason="no hay data/dgt.db")
def test_migracion_sobre_copia_de_la_base_actual(tmp_path):
    copia = tmp_path / "dgt.db"
    origen = sqlite3.connect(RUTA_REAL)
    with sqlite3.connect(copia) as destino:
        origen.backup(destino)
    origen.close()

    # Se reescena la base previa al refactor: sin registrar las migraciones y
    # con la definición antigua de la vista. Así el test da igual si la base
    # real ya la inicializó el bot o si aún no la ha tocado nadie.
    with conexion(copia) as conn:
        conn.execute("DROP TABLE IF EXISTS schema_migrations")
        conn.execute("DROP VIEW IF EXISTS estadisticas")
        conn.execute(VISTA_ANTIGUA)

    # Historial de prueba: una respuesta a una pregunta que pasa a desfasada.
    with conexion(copia) as conn:
        pid = conn.execute("SELECT id FROM preguntas LIMIT 1").fetchone()[0]
        conn.execute(
            "INSERT INTO respuestas (pregunta_id, elegida, acierto, dia) "
            "VALUES (?, 'a', 1, '2026-12-24')",
            (pid,),
        )
        conn.execute("UPDATE preguntas SET activa = 0 WHERE id = ?", (pid,))
        total_respuestas = conn.execute("SELECT COUNT(*) FROM respuestas").fetchone()[0]
        total_activas = conn.execute(
            "SELECT COUNT(*) FROM preguntas WHERE activa = 1"
        ).fetchone()[0]

    aplicadas = inicializar(copia)
    assert "001_recrear_vista_estadisticas" in aplicadas

    with conexion(copia) as conn:
        # El historial no se pierde.
        assert conn.execute("SELECT COUNT(*) FROM respuestas").fetchone()[0] == total_respuestas
        # La desfasada con historial sigue apareciendo, con su estado.
        filas = conn.execute("SELECT * FROM estadisticas WHERE id = ?", (pid,)).fetchall()
        assert len(filas) == 1
        assert filas[0]["estado"] == "desfasada"
        assert filas[0]["veces"] == 1
        # Las desfasadas sin historial siguen fuera: solo activas + historial.
        total_vista = conn.execute("SELECT COUNT(*) FROM estadisticas").fetchone()[0]
        assert total_vista == total_activas + 1

    # La definición resultante es exactamente la de una base recién creada.
    nueva = tmp_path / "nueva.db"
    inicializar(nueva)
    assert _sql_vista(copia) == _sql_vista(nueva)
