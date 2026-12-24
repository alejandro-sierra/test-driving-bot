from dgt_bot.config import ACTIVA, DESFASADA, IMAGEN_PENDIENTE
from dgt_bot.db import conexion, inicializar, insertar_pregunta
from dgt_bot.seleccion import (
    elegir_pregunta,
    marcar_desfasada,
    progreso_diario,
    registrar_respuesta,
)

DIA = "2026-12-24"


def _add(conn, enunciado, fecha=None, activa=ACTIVA, imagen=None, explicacion=None):
    insertar_pregunta(
        conn,
        enunciado=enunciado,
        opcion_a="A",
        opcion_b="B",
        opcion_c="C",
        correcta="b",
        imagen_url=imagen,
        explicacion=explicacion,
        fuente_url="https://example.org/test",
        fecha_publicacion=fecha,
        activa=activa,
    )


def test_orden_nuevas_recientes_falladas_y_mas_tiempo_sin_ver(tmp_path):
    db = tmp_path / "t.db"
    inicializar(db)
    with conexion(db) as conn:
        _add(conn, "vieja nueva", fecha="2013-2018")
        _add(conn, "nueva reciente", fecha="2026-06-01")
        _add(conn, "fallada", fecha="2013-2018")
        _add(conn, "sin ver mucho", fecha="2013-2018")
        _add(conn, "vista ayer", fecha="2013-2018")
        _add(conn, "pendiente de imagen", fecha="2026-12-01", activa=IMAGEN_PENDIENTE)
        _add(conn, "desfasada", fecha="2026-12-01", activa=DESFASADA)

        ids = {r["enunciado"]: r["id"] for r in conn.execute("SELECT id, enunciado FROM preguntas")}
        # Historial: una fallada y dos acertadas en días distintos
        registrar_respuesta(conn, ids["fallada"], "a", "2026-12-22")
        registrar_respuesta(conn, ids["sin ver mucho"], "b", "2026-12-01")
        registrar_respuesta(conn, ids["vista ayer"], "b", "2026-12-23")
        conn.execute("UPDATE respuestas SET respondida_en = '2026-12-22 10:00:00' WHERE pregunta_id = ?", (ids["fallada"],))
        conn.execute("UPDATE respuestas SET respondida_en = '2026-12-01 10:00:00' WHERE pregunta_id = ?", (ids["sin ver mucho"],))
        conn.execute("UPDATE respuestas SET respondida_en = '2026-12-23 10:00:00' WHERE pregunta_id = ?", (ids["vista ayer"],))

        assert elegir_pregunta(conn, DIA)["enunciado"] == "nueva reciente"
        registrar_respuesta(conn, ids["nueva reciente"], "b", DIA)
        assert elegir_pregunta(conn, DIA)["enunciado"] == "vieja nueva"
        registrar_respuesta(conn, ids["vieja nueva"], "b", DIA)
        # Después de las nuevas: fallada
        assert elegir_pregunta(conn, DIA)["enunciado"] == "fallada"
        registrar_respuesta(conn, ids["fallada"], "b", DIA)  # ya no está fallada
        # Resto: la que lleva más tiempo sin verse
        assert elegir_pregunta(conn, DIA)["enunciado"] == "sin ver mucho"


def test_no_repite_en_el_mismo_dia_si_hay_otras_y_si_no_las_hay(tmp_path):
    db = tmp_path / "t.db"
    inicializar(db)
    with conexion(db) as conn:
        _add(conn, "una")
        _add(conn, "dos")
        pid1 = conn.execute("SELECT id FROM preguntas WHERE enunciado='una'").fetchone()[0]
        registrar_respuesta(conn, pid1, "b", DIA)
        assert elegir_pregunta(conn, DIA)["enunciado"] == "dos"
        pid2 = conn.execute("SELECT id FROM preguntas WHERE enunciado='dos'").fetchone()[0]
        registrar_respuesta(conn, pid2, "b", DIA)
        # Ya no quedan otras: permite repetir, pero nunca la misma en seguida
        assert elegir_pregunta(conn, DIA, ultimo_id=pid2)["id"] == pid1


def test_progreso_por_bloques_y_desfasar(tmp_path):
    db = tmp_path / "t.db"
    inicializar(db)
    with conexion(db) as conn:
        for i in range(32):
            _add(conn, f"p{i}")
        pids = [r["id"] for r in conn.execute("SELECT id FROM preguntas ORDER BY id")]
        for pid in pids[:31]:
            registrar_respuesta(conn, pid, "b", DIA)
        prog = progreso_diario(conn, DIA)
        assert prog["respondidas"] == 31
        assert prog["bloque_actual"] == 2
        assert prog["bloques"][0] == {"num": 1, "total": 30, "aciertos": 30}
        assert prog["bloques"][1] == {"num": 2, "total": 1, "aciertos": 1}
        assert marcar_desfasada(conn, pids[31])
        assert conn.execute("SELECT activa FROM preguntas WHERE id=?", (pids[31],)).fetchone()[0] == DESFASADA
