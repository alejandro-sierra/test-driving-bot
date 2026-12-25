"""Resultado del test (APTO/SUSPENSO/incompleto) y repaso de fallos."""

from dgt_bot.comandos_repaso import _planificar_repaso
from dgt_bot.db import conexion, inicializar, insertar_pregunta
from dgt_bot.examen import (
    MAX_ERRORES,
    cerrar_test,
    crear_test,
    posiciones_tipo,
    responder,
    siguiente_tipo,
    teclado_resultado,
    texto_repaso,
    texto_resultado,
    ultimo_test_cerrado,
)


def _preparar(
    tmp_path,
    *,
    aciertos=25,
    fallos=3,
    terminado=False,
    nombre="t.db",
    explicacion=None,
):
    """Test de 30 preguntas cerrado con el reparto indicado.

    Las `aciertos` primeras se aciertan ('b' es la correcta), las `fallos`
    siguientes se fallan y el resto queda sin responder.
    """
    db = tmp_path / nombre
    inicializar(db)
    with conexion(db) as conn:
        for i in range(30):
            insertar_pregunta(
                conn,
                enunciado=f"Pregunta {i}",
                opcion_a=f"Opción A {i}",
                opcion_b=f"Opción B {i}",
                opcion_c=f"Opción C {i}",
                correcta="b",
                explicacion=explicacion,
                imagen_url=f"{i}.jpg",
                fuente_url="https://example.org/q",
                activa=1,
            )
        test_id = crear_test(conn)
        posicion = 1
        for _ in range(aciertos):
            responder(conn, test_id, posicion, "b")
            posicion += 1
        for _ in range(fallos):
            responder(conn, test_id, posicion, "a")
            posicion += 1
        cerrado = cerrar_test(conn, test_id, terminado_manualmente=terminado)
    return db, test_id, cerrado


def test_apto_con_tres_errores_como_maximo(tmp_path):
    # 27 aciertos y 3 fallos → apto (3 errores).
    _, _, cerrado = _preparar(tmp_path, aciertos=27, fallos=3, nombre="a.db")
    assert cerrado["resultado"] == "apto"
    assert cerrado["fallos"] + cerrado["sin_responder"] <= MAX_ERRORES

    # 26 aciertos y 4 fallos → suspenso.
    _, _, cerrado = _preparar(tmp_path, aciertos=26, fallos=4, nombre="b.db")
    assert cerrado["resultado"] == "suspenso"


def test_sin_responder_cuenta_como_error(tmp_path):
    # 27 aciertos, 2 fallos y 1 sin responder → 3 errores → apto.
    _, _, cerrado = _preparar(tmp_path, aciertos=27, fallos=2, nombre="a.db")
    assert (cerrado["aciertos"], cerrado["fallos"], cerrado["sin_responder"]) == (
        27,
        2,
        1,
    )
    assert cerrado["resultado"] == "apto"

    # 2 fallos + 2 sin responder → 4 errores → suspenso.
    _, _, cerrado = _preparar(tmp_path, aciertos=26, fallos=2, nombre="b.db")
    assert cerrado["resultado"] == "suspenso"


def test_terminar_con_sin_responder_da_incompleto(tmp_path):
    _, _, cerrado = _preparar(
        tmp_path, aciertos=25, fallos=3, terminado=True, nombre="a.db"
    )
    assert cerrado["sin_responder"] == 2
    assert cerrado["resultado"] == "incompleto"

    # /terminar sin nada pendiente clasifica normal.
    _, _, cerrado = _preparar(
        tmp_path, aciertos=27, fallos=3, terminado=True, nombre="b.db"
    )
    assert cerrado["sin_responder"] == 0
    assert cerrado["resultado"] == "apto"


def test_tiempo_agotado_con_sin_responder_no_es_incompleto(tmp_path):
    """El cierre por tiempo (o por completar) clasifica con los fallos."""
    _, _, cerrado = _preparar(
        tmp_path, aciertos=25, fallos=3, terminado=False, nombre="a.db"
    )
    assert cerrado["sin_responder"] == 2
    assert cerrado["resultado"] == "suspenso"  # 5 errores


def test_sin_responder_no_se_registra_como_fallada(tmp_path):
    db, test_id, cerrado = _preparar(
        tmp_path, aciertos=27, fallos=1, nombre="a.db"
    )
    with conexion(db) as conn:
        # Solo las respondidas tienen fila en el historial.
        assert conn.execute("SELECT COUNT(*) FROM respuestas").fetchone()[0] == 28
        sin_responder = [
            fila["pregunta_id"]
            for fila in conn.execute(
                "SELECT pregunta_id FROM test_preguntas"
                " WHERE test_id = ? AND elegida IS NULL",
                (test_id,),
            )
        ]
        assert len(sin_responder) == 2
        for pid in sin_responder:
            assert (
                conn.execute(
                    "SELECT COUNT(*) FROM respuestas WHERE pregunta_id = ?", (pid,)
                ).fetchone()[0]
                == 0
            )
        # Y en la vista siguen como "nueva": no se convierten en falladas.
        estados = {
            fila["id"]: fila["estado"]
            for fila in conn.execute(
                "SELECT id, estado FROM estadisticas WHERE id IN (%s)"
                % ",".join("?" * len(sin_responder)),
                sin_responder,
            )
        }
        assert set(estados.values()) == {"nueva"}


def test_texto_resultado_renunta_resultado_contadores_y_tiempo(tmp_path):
    _, _, cerrado = _preparar(tmp_path, aciertos=27, fallos=3, nombre="a.db")
    texto = texto_resultado(cerrado)

    assert "APTO" in texto
    assert "27 aciertos" in texto and "3 fallos" in texto
    assert "0 sin responder" in texto
    assert "min" in texto and "s" in texto


def test_repaso_de_fallos_uno_en_uno(tmp_path):
    db, test_id, cerrado = _preparar(
        tmp_path, aciertos=25, fallos=3, explicacion="Porque la DGT lo dice."
    )
    tid = str(test_id)
    with conexion(db) as conn:
        # El resumen sale del menú.
        plan = _planificar_repaso(conn, test_id, ["p", tid, "menu"])
        assert plan[0] == "menu" and plan[1]["id"] == test_id

        # Primera fallada (posición 0 = la primera) y su siguiente.
        plan = _planificar_repaso(conn, test_id, ["p", tid, "f", "0"])
        assert plan[0] == "pregunta"
        _, primera, tipo, siguiente = plan
        assert tipo == "falladas"
        assert primera["acierto"] == 0
        assert siguiente is not None and siguiente > primera["posicion"]

        # Se recorren todas, una a una, hasta el final.
        posiciones = posiciones_tipo(conn, test_id, "falladas")
        assert posiciones == [26, 27, 28]
        assert plan[3] == posiciones[1]
        plan = _planificar_repaso(conn, test_id, ["p", tid, "f", str(posiciones[1])])
        assert plan[3] == posiciones[2]
        plan = _planificar_repaso(conn, test_id, ["p", tid, "f", str(posiciones[2])])
        assert plan[3] is None  # la última: el botón vuelve al resumen

        # Las sin responder van aparte, por su propio botón.
        plan = _planificar_repaso(conn, test_id, ["p", tid, "s", "0"])
        assert plan[0] == "pregunta" and plan[2] == "sin responder"
        assert plan[1]["elegida"] is None
        assert posiciones_tipo(conn, test_id, "sin responder") == [29, 30]

        # Marcar desfasada desde el repaso.
        plan = _planificar_repaso(
            conn, test_id, ["p", tid, "d", str(primera["pregunta_id"])]
        )
        assert plan == ("desfasada", primera["pregunta_id"])


def test_repaso_solo_sobre_un_test_cerrado(tmp_path):
    db, test_id, _ = _preparar(tmp_path, nombre="a.db")
    with conexion(db) as conn:
        conn.execute("UPDATE tests SET estado = 'activo' WHERE id = ?", (test_id,))
        assert _planificar_repaso(conn, test_id, ["p", str(test_id), "menu"]) == (
            "alerta",
            "Ese test no está cerrado.",
        )
        assert _planificar_repaso(conn, 999999, ["p", "999999", "menu"]) == (
            "alerta",
            "Ese test no existe.",
        )


def test_repaso_sin_fallos_avisa(tmp_path):
    db, test_id, _ = _preparar(tmp_path, aciertos=30, fallos=0, nombre="a.db")
    with conexion(db) as conn:
        assert posiciones_tipo(conn, test_id, "falladas") == []
        plan = _planificar_repaso(conn, test_id, ["p", str(test_id), "f", "0"])
        assert plan[0] == "alerta"
        # Y el resumen no ofrece botón de fallos.
        test = ultimo_test_cerrado(conn)
        assert test["resultado"] == "apto"
        assert teclado_resultado(test) is None


def test_teclado_resultado_separa_fallos_de_sin_responder(tmp_path):
    _, _, cerrado = _preparar(tmp_path, aciertos=27, fallos=2, nombre="a.db")
    markup = teclado_resultado(cerrado)
    datos = [
        boton.callback_data
        for fila in markup.inline_keyboard
        for boton in fila
    ]
    assert datos == [f"p:{cerrado['id']}:f:0", f"p:{cerrado['id']}:s:0"]
    textos = [
        boton.text for fila in markup.inline_keyboard for boton in fila
    ]
    assert textos == ["🔁 Revisar fallos (2)", "⏸ Sin responder (1)"]


def test_texto_repaso_muestra_mi_respuesta_y_la_correcta(tmp_path):
    db, test_id, _ = _preparar(
        tmp_path,
        aciertos=25,
        fallos=3,
        explicacion="La señalización manda.",
        nombre="a.db",
    )
    with conexion(db) as conn:
        plan = _planificar_repaso(conn, test_id, ["p", str(test_id), "f", "0"])
        fila = plan[1]
        texto = texto_repaso(fila, "falladas")

    assert f"❌ Fallada · Pregunta {fila['posicion']}" in texto
    assert fila["enunciado"] in texto
    assert "🙋 Mi respuesta: A" in texto
    assert f"✅ Correcta: B — {fila['opcion_b']}" in texto
    assert "📖 La señalización manda." in texto
    assert f"🖼 Imagen: {fila['imagen_url']}" in texto
    # Sin corrección antes de tiempo: el repaso es después de cerrar.
    assert f"Pregunta {fila['posicion']}/30" not in texto


def test_texto_repaso_de_una_sin_responder(tmp_path):
    db, test_id, _ = _preparar(tmp_path, aciertos=26, fallos=2, nombre="a.db")
    with conexion(db) as conn:
        pendientes = posiciones_tipo(conn, test_id, "sin responder")
        assert len(pendientes) == 2

        plan = _planificar_repaso(conn, test_id, ["p", str(test_id), "s", "0"])
        texto = texto_repaso(plan[1], "sin responder")

        assert plan[1]["posicion"] == pendientes[0]
        assert siguiente_tipo(
            conn, test_id, "sin responder", plan[1]["posicion"]
        ) == pendientes[1]

    assert "⏸ Sin responder" in texto
    assert "🙋 Mi respuesta: —" in texto
    assert "✅ Correcta: B" in texto
