"""Selección de preguntas para un test: repaso, nuevas y vistas hace tiempo."""

from dgt_bot.config import ACTIVA, DESFASADA, IMAGEN_PENDIENTE
from dgt_bot.db import conexion, inicializar, insertar_pregunta
from dgt_bot.seleccion import elegir_para_examen

DIA = "2026-12-24"


def _add(conn, enunciado, fecha=None, activa=ACTIVA):
    insertar_pregunta(
        conn,
        enunciado=enunciado,
        opcion_a="A",
        opcion_b="B",
        opcion_c="C",
        correcta="b",
        fuente_url="https://example.org/test",
        fecha_publicacion=fecha,
        activa=activa,
    )


def _responder(conn, pid, dia, acierto, respondida_en):
    """Inserta una respuesta directamente para fijar fechas exactas."""
    conn.execute(
        "INSERT INTO respuestas (pregunta_id, elegida, acierto, dia, respondida_en) "
        "VALUES (?, ?, ?, ?, ?)",
        (pid, "b" if acierto else "a", int(acierto), dia, respondida_en),
    )


def _estados(conn) -> dict:
    return {
        fila["id"]: fila["estado"]
        for fila in conn.execute("SELECT id, estado FROM estadisticas")
    }


def test_hasta_diez_repaso_y_el_resto_nuevas(tmp_path):
    db = tmp_path / "t.db"
    inicializar(db)
    with conexion(db) as conn:
        # 12 falladas (exceden el cupo de 10) + 25 nuevas fechadas + 1 sin fecha
        for i in range(12):
            _add(conn, f"fallada {i}")
        for i in range(25):
            _add(conn, f"nueva {i}", fecha="2026-06-01")
        _add(conn, "sin fecha")  # el juego vigente: se antepone a las fechadas
        for fila in conn.execute(
            "SELECT id FROM preguntas WHERE enunciado LIKE 'fallada %'"
        ):
            _responder(conn, fila["id"], "2026-12-20", False, "2026-12-20 10:00:00")

        estados = _estados(conn)
        assert list(estados.values()).count("fallada") == 12

        elegidas = elegir_para_examen(conn, limite=30, max_repaso=10)

    assert len(elegidas) == 30
    ids = [f["id"] for f in elegidas]
    assert len(set(ids)) == 30  # sin repetir
    estados_elegidos = [f["estado"] for f in elegidas]
    assert estados_elegidos.count("fallada") == 10  # cupo respetado
    assert estados_elegidos.count("nueva") == 20
    # El repaso va primero y, dentro de él, la menos vista
    assert estados_elegidos[:10] == ["fallada"] * 10
    assert elegidas[0]["ultima_vez_utc"] <= elegidas[9]["ultima_vez_utc"]
    # Entre las nuevas, la sin fecha (juego vigente) va antes que las fechadas
    assert estados_elegidos[10] == "nueva"
    assert elegidas[10]["enunciado"] == "sin fecha"


def test_completa_con_las_vistas_hace_mas_tiempo(tmp_path):
    db = tmp_path / "t.db"
    inicializar(db)
    with conexion(db) as conn:
        # 5 nuevas + 40 dominadas (vistas, sin fallar) → no llegan las nuevas
        for i in range(5):
            _add(conn, f"nueva {i}", fecha="2026-06-01")
        for i in range(40):
            _add(conn, f"vista {i}")
            pid = conn.execute(
                "SELECT id FROM preguntas WHERE enunciado = ?", (f"vista {i}",)
            ).fetchone()[0]
            # Tres aciertos en días distintos → dominada, con fecha conocida
            for dia in ("2026-12-01", "2026-12-02", "2026-12-03"):
                _responder(conn, pid, dia, True, f"{dia} 09:00:00")

        estados = _estados(conn)
        assert list(estados.values()).count("nueva") == 5
        assert list(estados.values()).count("dominada") == 40

        elegidas = elegir_para_examen(conn, limite=30, max_repaso=10)

    assert len(elegidas) == 30
    ids = [f["id"] for f in elegidas]
    assert len(set(ids)) == 30
    estados_elegidos = [f["estado"] for f in elegidas]
    # 5 nuevas + 25 dominadas completan el cupo
    assert estados_elegidos.count("nueva") == 5
    assert estados_elegidos.count("dominada") == 25
    # Las dominadas entran por orden: la que lleva más tiempo sin verse
    dominadas = [f for f in elegidas if f["estado"] == "dominada"]
    fechas = [f["ultima_vez_utc"] for f in dominadas]
    assert fechas == sorted(fechas)


def test_solo_activas_y_sin_repetir(tmp_path):
    db = tmp_path / "t.db"
    inicializar(db)
    with conexion(db) as conn:
        for i in range(3):
            _add(conn, f"activa {i}")
        _add(conn, "desfasada", activa=DESFASADA)
        _add(conn, "pendiente", activa=IMAGEN_PENDIENTE)

        estados = _estados(conn)
        assert estados is not None
        elegidas = elegir_para_examen(conn, limite=30)

    assert len(elegidas) == 3
    assert all(f["activa"] == ACTIVA for f in elegidas)
    assert len({f["id"] for f in elegidas}) == 3


def test_no_excede_lo_disponible(tmp_path):
    db = tmp_path / "t.db"
    inicializar(db)
    with conexion(db) as conn:
        for i in range(7):
            _add(conn, f"p{i}")
        elegidas = elegir_para_examen(conn, limite=30)
    assert len(elegidas) == 7
