"""Modo examen: crear el test, responder, saltar, cerrar y el reloj."""

from datetime import datetime, timedelta, timezone

import pytest

from dgt_bot.comandos_examen import _planificar_examen
from dgt_bot.db import conexion, inicializar, insertar_pregunta
from dgt_bot.examen import (
    DURACION_S,
    cerrar_test,
    crear_test,
    marcar_saltada,
    obtener_test,
    posiciones_pendientes,
    posiciones_saltadas,
    pregunta_de_posicion,
    responder,
    restante_s,
    siguiente_sin_responder,
    test_abierto as hay_test_abierto,
    texto_test,
)

FORMATO = "%Y-%m-%d %H:%M:%S"


def _crear(tmp_path, n=40, nombre="t.db"):
    """Base con n preguntas activas (suficientes para un test de 30)."""
    db = tmp_path / nombre
    inicializar(db)
    with conexion(db) as conn:
        for i in range(n):
            insertar_pregunta(
                conn,
                enunciado=f"Pregunta número {i}",
                opcion_a=f"Opción A {i}",
                opcion_b=f"Opción B {i}",
                opcion_c=f"Opción C {i}",
                correcta="b",
                fuente_url="https://example.org/q",
                activa=1,
            )
    return db


def test_crear_test_reparte_30_preguntas_sin_repeticion(tmp_path):
    db = _crear(tmp_path)
    with conexion(db) as conn:
        assert hay_test_abierto(conn) is None
        test_id = crear_test(conn)
        test = obtener_test(conn, test_id)
        assert test["estado"] == "activo"
        assert test["duracion_s"] == DURACION_S
        assert test["aciertos"] is None  # sin cerrar no hay contadores

        filas = conn.execute(
            "SELECT posicion, pregunta_id FROM test_preguntas WHERE test_id = ?"
            " ORDER BY posicion",
            (test_id,),
        ).fetchall()
        assert [f["posicion"] for f in filas] == list(range(1, 31))
        assert len({f["pregunta_id"] for f in filas}) == 30  # sin repetir
        assert posiciones_pendientes(conn, test_id) == list(range(1, 31))


def test_un_solo_test_a_la_vez(tmp_path):
    db = _crear(tmp_path)
    with conexion(db) as conn:
        crear_test(conn)
        with pytest.raises(ValueError, match="en curso"):
            crear_test(conn)
        assert hay_test_abierto(conn) is not None

    pocas = _crear(tmp_path, 12, "pocas.db")
    with conexion(pocas) as conn:
        with pytest.raises(ValueError, match="solo hay 12"):
            crear_test(conn)


def test_respuesta_se_guarda_sin_correccion(tmp_path):
    db = _crear(tmp_path)
    with conexion(db) as conn:
        test_id = crear_test(conn)
        fila = pregunta_de_posicion(conn, test_id, 1)
        texto = texto_test(fila, 30)

        # El texto no revela cuál es la correcta ni corrige.
        assert "Pregunta 1/30" in texto
        assert "B) Opción B" in texto
        assert "✅" not in texto and "❌" not in texto

        resultado = responder(conn, test_id, 1, "b")
        assert resultado is not None
        acierto, pregunta = resultado
        assert acierto == 1
        assert pregunta["id"] == fila["pregunta_id"]

        tp = conn.execute(
            "SELECT * FROM test_preguntas WHERE test_id = ? AND posicion = 1",
            (test_id,),
        ).fetchone()
        assert tp["elegida"] == "b"
        assert tp["acierto"] == 1
        # Y la respuesta queda en el historial, ligada al test.
        resp = conn.execute(
            "SELECT * FROM respuestas WHERE test_id = ?", (test_id,)
        ).fetchall()
        assert len(resp) == 1
        assert resp[0]["pregunta_id"] == fila["pregunta_id"]


def test_doble_pulsacion_no_duplica_respuesta(tmp_path):
    db = _crear(tmp_path)
    with conexion(db) as conn:
        test_id = crear_test(conn)
        assert responder(conn, test_id, 1, "b") is not None
        assert responder(conn, test_id, 1, "a") is None  # ya respondida

        assert conn.execute("SELECT COUNT(*) FROM respuestas").fetchone()[0] == 1
        # En otro test la misma pregunta se puede volver a responder.
        assert cerrar_test(conn, test_id) is not None
        otro = crear_test(conn)
        assert responder(conn, otro, 1, "a") is not None


def test_saltar_y_volver_a_las_saltadas(tmp_path):
    db = _crear(tmp_path)
    with conexion(db) as conn:
        test_id = crear_test(conn)
        marcar_saltada(conn, test_id, 1)
        marcar_saltada(conn, test_id, 3)
        assert posiciones_saltadas(conn, test_id) == [1, 3]

        # Avanzar: se salta la 1, toca la 2; la 3 está saltada.
        assert siguiente_sin_responder(conn, test_id, 1, excluir=1) == 2
        # Al final del recorrido se envuelve a las pendientes (saltadas incluidas).
        assert siguiente_sin_responder(conn, test_id, 30) == 1

        # Responder una saltada la retira de la lista de saltadas.
        assert responder(conn, test_id, 1, "b") is not None
        assert posiciones_saltadas(conn, test_id) == [3]
        pendientes = posiciones_pendientes(conn, test_id)
        assert 1 not in pendientes and pendientes == list(range(2, 31))


def test_responder_todo_lo_demas_cierra_el_test(tmp_path):
    db = _crear(tmp_path)
    with conexion(db) as conn:
        test_id = crear_test(conn)
        marcar_saltada(conn, test_id, 5)

        # Se responden 29 (sin la 5): sigue abierto.
        for pos in list(range(1, 31)):
            if pos != 5:
                responder(conn, test_id, pos, "b")
        assert hay_test_abierto(conn) is not None
        assert posiciones_pendientes(conn, test_id) == [5]

        # Se responde la saltada: es la última, cierra el test.
        assert siguiente_sin_responder(conn, test_id, 4) == 5
        responder(conn, test_id, 5, "a")  # fallada
        assert siguiente_sin_responder(conn, test_id, 5) is None
        assert cerrar_test(conn, test_id) is not None
        assert hay_test_abierto(conn) is None


def test_cierre_calcula_contadores_sin_penalizar_los_sin_responder(tmp_path):
    db = _crear(tmp_path)
    with conexion(db) as conn:
        test_id = crear_test(conn)
        responder(conn, test_id, 1, "b")  # acierto
        responder(conn, test_id, 2, "a")  # fallo
        # 28 sin responder: no se marcan como falladas ni crean respuestas.
        cerrado = cerrar_test(conn, test_id)

        assert cerrado["aciertos"] == 1
        assert cerrado["fallos"] == 1
        assert cerrado["sin_responder"] == 28
        assert cerrado["estado"] == "cerrado"
        assert cerrado["tiempo_s"] >= 0
        assert (
            conn.execute("SELECT COUNT(*) FROM respuestas").fetchone()[0] == 2
        )

        # Cerrar dos veces no cambia nada.
        assert cerrar_test(conn, test_id) is None
        assert hay_test_abierto(conn) is None


def test_el_reloj_sobrevive_a_un_reinicio(tmp_path):
    db = _crear(tmp_path)
    with conexion(db) as conn:
        test_id = crear_test(conn)
        test = obtener_test(conn, test_id)
        inicio = datetime.strptime(test["creado_en"], FORMATO).replace(
            tzinfo=timezone.utc
        )

    # 25 minutos después "reinicia" el bot: el test sigue y queda 1:00.
    with conexion(db) as conn:
        test = obtener_test(conn, test_id)
        ahora = inicio + timedelta(minutes=25)
        assert restante_s(test, ahora) == 300
        assert restante_s(test, inicio + timedelta(minutes=31)) < 0  # vencido

        # Y la pausa resta del tiempo consumido.
        conn.execute(
            "UPDATE tests SET estado = 'pausado', pausado_en = ? WHERE id = ?",
            (ahora.strftime(FORMATO), test_id),
        )
        test = obtener_test(conn, test_id)
        resto_en_pausa = restante_s(test, ahora + timedelta(minutes=10))
        assert resto_en_pausa == 300  # la pausa no consume


def test_rechaza_botones_de_un_test_cerrado_o_pausado(tmp_path):
    db = _crear(tmp_path)
    with conexion(db) as conn:
        test_id = crear_test(conn)
        tid = str(test_id)

        # Pausado: los botones no responden.
        conn.execute(
            "UPDATE tests SET estado = 'pausado' WHERE id = ?", (test_id,)
        )
        assert _planificar_examen(conn, test_id, ["t", tid, "r", "1", "a"]) == (
            "alerta",
            "El test ya no está activo.",
        )

        # Cerrado (por tiempo o por /terminar): igual.
        conn.execute(
            "UPDATE tests SET estado = 'cerrado' WHERE id = ?", (test_id,)
        )
        assert _planificar_examen(conn, test_id, ["t", tid, "saltar", "1"]) == (
            "alerta",
            "El test ya no está activo.",
        )

        # Un test inexistente también se rechaza.
        assert _planificar_examen(conn, 9999, ["t", "9999", "r", "1", "a"]) == (
            "alerta",
            "Ese test no existe.",
        )


def test_un_botón_tras_agotarse_el_tiempo_cierra_el_test(tmp_path):
    db = _crear(tmp_path)
    with conexion(db) as conn:
        test_id = crear_test(conn)
        # 31 minutos después el test sigue "activo" en la BD (no hubo reloj).
        conn.execute(
            "UPDATE tests SET creado_en = ? WHERE id = ?",
            (
                (
                    datetime.now(timezone.utc) - timedelta(minutes=31)
                ).strftime(FORMATO),
                test_id,
            ),
        )

        plan = _planificar_examen(conn, test_id, ["t", str(test_id), "r", "1", "a"])
        assert plan == ("alerta", "⏰ Se acabó el tiempo del test.")
        # Y la pulsación lo cerró, con el tiempo congelado en la duración.
        test = obtener_test(conn, test_id)
        assert test["estado"] == "cerrado"
        assert test["tiempo_s"] == DURACION_S


def test_planificar_respuesta_avanza_y_cierra(tmp_path):
    db = _crear(tmp_path)
    with conexion(db) as conn:
        test_id = crear_test(conn)
        tid = str(test_id)

        plan = _planificar_examen(conn, test_id, ["t", tid, "r", "1", "b"])
        assert plan[0] == "avanzar"
        assert plan[1] == 2  # siguiente sin responder

        # Doble pulsación: alerta y no avanza.
        plan = _planificar_examen(conn, test_id, ["t", tid, "r", "1", "a"])
        assert plan == ("alerta", "Esa pregunta ya estaba respondida.")

        # Callback con formato inválido: se ignora en silencio.
        assert _planificar_examen(conn, test_id, ["t", tid, "r", "x", "z"]) == (
            "nada",
        )


def test_texto_test_escapea_html():
    texto = texto_test(
        {
            "posicion": 3,
            "enunciado": "¿Qué dice <A> & C?",
            "opcion_a": "Sí <b>",
            "opcion_b": "No",
            "opcion_c": "Tal vez",
            "imagen_url": "6288.jpg",
        },
        30,
    )
    assert "Pregunta 3/30" in texto
    assert "&lt;A&gt; &amp; C?" in texto
    assert "Sí &lt;b&gt;" in texto
    assert "Imagen: 6288.jpg" in texto


def test_planificar_saltar_ofrece_las_saltadas_al_acabar(tmp_path):
    db = _crear(tmp_path)
    with conexion(db) as conn:
        test_id = crear_test(conn)
        tid = str(test_id)

        # Se responden todas menos la última.
        for pos in range(1, 30):
            responder(conn, test_id, pos, "b")

        # Al saltar la última no queda ninguna directa: se ofrecen las saltadas.
        plan = _planificar_examen(conn, test_id, ["t", tid, "saltar", "30"])
        assert plan[0] == "saltadas_fin"
        assert plan[1] == [30]

        # Y "ir" lleva a una de ellas.
        assert _planificar_examen(conn, test_id, ["t", tid, "ir", "30"]) == (
            "ir",
            30,
        )
        # Sin saltadas visibles (la única es la actual) → alerta.
        assert _planificar_examen(conn, test_id, ["t", tid, "saltadas", "30"]) == (
            "alerta",
            "No hay preguntas saltadas.",
        )
