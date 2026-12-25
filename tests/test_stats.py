"""Texto de /stats: totales, hoy, últimos tests y más falladas."""

from dgt_bot.config import ACTIVA, DESFASADA, IMAGEN_PENDIENTE
from dgt_bot.db import conexion, inicializar, insertar_pregunta
from dgt_bot.estadisticas import texto_stats

HOY = "2026-12-25"
AYER = "2026-12-24"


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


def _respuesta(conn, pregunta_id, dia, acierto, elegida=None):
    conn.execute(
        "INSERT INTO respuestas (pregunta_id, elegida, acierto, dia) "
        "VALUES (?, ?, ?, ?)",
        (pregunta_id, elegida or ("b" if acierto else "a"), int(acierto), dia),
    )


def _test(conn, resultado, aciertos, fallos, sin_responder, tiempo_s):
    cur = conn.execute(
        "INSERT INTO tests (estado, creado_en, cerrado_en, aciertos, fallos,"
        " sin_responder, tiempo_s, resultado) VALUES"
        " ('cerrado', '2026-12-24 10:00:00', '2026-12-24 10:30:00',"
        " ?, ?, ?, ?, ?)",
        (aciertos, fallos, sin_responder, tiempo_s, resultado),
    )
    return cur.lastrowid


def test_stats_vacio(tmp_path):
    db = tmp_path / "t.db"
    inicializar(db)
    with conexion(db) as conn:
        texto = texto_stats(conn, HOY)

    assert "0 preguntas" in texto
    assert f"Hoy ({HOY}): 0/120" in texto
    assert "120 = 4 tests de 30" in texto
    assert "ninguno todavía" in texto
    assert "ninguna, todo acertado" in texto
    assert "—%" in texto


def test_stats_totales_hoy_tests_y_falladas(tmp_path):
    db = tmp_path / "t.db"
    inicializar(db)
    with conexion(db) as conn:
        for i in range(3):
            _add(conn, f"activa {i}")
        _add(conn, "pendiente", activa=IMAGEN_PENDIENTE)
        _add(conn, "desfasada", activa=DESFASADA)
        ids = {
            fila["enunciado"]: fila["id"]
            for fila in conn.execute("SELECT id, enunciado FROM preguntas")
        }

        # Historial: una fallada dos veces (ayer y hoy) y un acierto hoy.
        _respuesta(conn, ids["activa 0"], AYER, acierto=0)
        _respuesta(conn, ids["activa 0"], HOY, acierto=0)
        _respuesta(conn, ids["activa 1"], HOY, acierto=1)

        _test(conn, "suspenso", 25, 4, 1, 1800)
        _test(conn, "apto", 28, 2, 0, 900)

        texto = texto_stats(conn, HOY)

    assert "5 preguntas · 3 activas · 1 con imagen pendiente · 1 desfasada" in texto
    assert "Respondidas: 3 · aciertos 1 (33%)" in texto
    assert f"Hoy ({HOY}): 2/120 · 1 acierto · 1 fallo" in texto
    assert "120 = 4 tests de 30" in texto

    # Últimos tests, del más reciente al más antiguo.
    assert "#2 🏅 APTO — 28✔ 2✘ 0⏸ · 15 min 0 s" in texto
    assert "#1 ❌ SUSPENSO — 25✔ 4✘ 1⏸ · 30 min 0 s" in texto
    assert texto.index("#2") < texto.index("#1")

    # Más falladas: la que más fallos acumula, con su enunciado.
    assert "🔥 Más falladas:" in texto
    assert f"(#{ids['activa 0']}, 2 fallos)" in texto
    assert "activa 0" in texto


def test_stats_escapa_el_html_del_enunciado(tmp_path):
    db = tmp_path / "t.db"
    inicializar(db)
    with conexion(db) as conn:
        _add(conn, "¿Qué dice <A> & B?")
        pid = conn.execute("SELECT id FROM preguntas").fetchone()[0]
        _respuesta(conn, pid, HOY, acierto=0)
        texto = texto_stats(conn, HOY)

    assert "&lt;A&gt; &amp; B?" in texto
    assert "<A>" not in texto


def test_stats_recorta_enunciados_largos(tmp_path):
    db = tmp_path / "t.db"
    inicializar(db)
    enunciado = "palabra " * 30  # mucho más largo que el ancho permitido
    with conexion(db) as conn:
        _add(conn, enunciado.strip())
        pid = conn.execute("SELECT id FROM preguntas").fetchone()[0]
        _respuesta(conn, pid, HOY, acierto=0)
        texto = texto_stats(conn, HOY)

    assert "…" in texto
    assert enunciado.strip() not in texto
