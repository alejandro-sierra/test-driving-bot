"""Reloj del test: pausa, avisos 15/5/1 y cierre automático al vencer."""

from datetime import datetime, timedelta, timezone

from dgt_bot.db import conexion, inicializar
from dgt_bot.examen import (
    aviso_pendiente,
    evaluar_reloj,
    marcar_avisos,
    obtener_test,
    pausar_test,
    reanudar_test,
    restante_s,
    test_abierto as hay_test_abierto,
)

FORMATO = "%Y-%m-%d %H:%M:%S"


def _utc(texto: str) -> datetime:
    return datetime.strptime(texto, FORMATO).replace(tzinfo=timezone.utc)


def _test(conn, creado_en: datetime, estado: str = "activo") -> int:
    """Inserta un test directamente para controlar el instante de arranque."""
    cur = conn.execute(
        "INSERT INTO tests (estado, creado_en, duracion_s) VALUES (?, ?, 1800)",
        (estado, creado_en.strftime(FORMATO)),
    )
    return cur.lastrowid


def _con_test(tmp_path, estado="activo", hace_min=0, nombre="t.db"):
    """Base con un test cuyo arranque fue hace_min minutos."""
    db = tmp_path / nombre
    inicializar(db)
    inicio = datetime.now(timezone.utc) - timedelta(minutes=hace_min)
    with conexion(db) as conn:
        test_id = _test(conn, inicio, estado)
    return db, test_id


def test_pausa_congela_el_tiempo_y_se_acumula(tmp_path):
    db, test_id = _con_test(tmp_path, hace_min=5)
    with conexion(db) as conn:
        assert pausar_test(conn, test_id) is None
        assert hay_test_abierto(conn)["estado"] == "pausado"

        # La pausa arrancó hace 5 minutos (así se puede fijar el reloj).
        conn.execute(
            "UPDATE tests SET pausado_en = ? WHERE id = ?",
            (
                (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime(FORMATO),
                test_id,
            ),
        )
        # En pausa el reloj no corre: el test sigue con su tiempo completo.
        assert restante_s(obtener_test(conn, test_id), datetime.now(timezone.utc)) == 1800
        # Y no se puede pausar dos veces.
        assert pausar_test(conn, test_id) == "El test ya está en pausa."

        assert reanudar_test(conn, test_id) is None
        test = obtener_test(conn, test_id)
        assert test["estado"] == "activo"
        assert test["pausa_total_s"] == 300
        assert test["pausado_en"] is None
        # La pausa compensa los 5 minutos transcurridos: queda el tiempo completo.
        assert restante_s(test, datetime.now(timezone.utc)) == 1800
        # Reanudar sin pausa no tiene sentido.
        assert reanudar_test(conn, test_id) == "El test no está en pausa."


def test_pausa_sobre_un_test_inexistente_o_cerrado(tmp_path):
    db, test_id = _con_test(tmp_path, hace_min=1)
    with conexion(db) as conn:
        assert pausar_test(conn, 999999) == "Ese test no existe."
        assert reanudar_test(conn, 999999) == "Ese test no existe."
        conn.execute("UPDATE tests SET estado = 'cerrado' WHERE id = ?", (test_id,))
        assert pausar_test(conn, test_id) == "El test ya está cerrado."
        assert reanudar_test(conn, test_id) == "El test ya está cerrado."
        # Un test cerrado ya no aparece como abierto.
        assert hay_test_abierto(conn) is None


def test_avisos_15_5_1_se_envian_una_sola_vez(tmp_path):
    db, test_id = _con_test(tmp_path, hace_min=0)
    with conexion(db) as conn:
        test = obtener_test(conn, test_id)
        inicio = _utc(test["creado_en"])

        # Aún quedan más de 15 minutos: nada que avisar.
        assert aviso_pendiente(test, inicio + timedelta(minutes=14)) is None

        # Quedan 15 → toca avisar.
        ahora = inicio + timedelta(minutes=15)
        assert aviso_pendiente(test, ahora) == (15, [15])
        marcar_avisos(conn, test_id, [15])
        # Marcado: no se repite.
        assert aviso_pendiente(obtener_test(conn, test_id), ahora) is None

        # Quedan 5 → segundo aviso.
        ahora = _utc(test["creado_en"]) + timedelta(minutes=25)
        assert aviso_pendiente(obtener_test(conn, test_id), ahora) == (5, [15, 5])
        marcar_avisos(conn, test_id, [15, 5])
        assert aviso_pendiente(obtener_test(conn, test_id), ahora) is None

        # Queda 1 → último aviso.
        ahora = _utc(test["creado_en"]) + timedelta(minutes=29)
        assert aviso_pendiente(obtener_test(conn, test_id), ahora) == (1, [15, 5, 1])
        marcar_avisos(conn, test_id, [15, 5, 1])
        assert aviso_pendiente(obtener_test(conn, test_id), ahora) is None


def test_avisos_atrasados_se_anuncian_sin_repetir(tmp_path):
    """Si el bot estuvo caído se anuncia el más urgente y se marcan todos."""
    db, test_id = _con_test(tmp_path, hace_min=0)
    with conexion(db) as conn:
        test = obtener_test(conn, test_id)
        ahora = _utc(test["creado_en"]) + timedelta(minutes=26)  # quedan 4 min

        minutos, cruzados = aviso_pendiente(test, ahora)
        assert minutos == 5  # el más urgente de los pendientes
        assert cruzados == [15, 5]  # pero se marcan los dos
        marcar_avisos(conn, test_id, cruzados)

        # A los 3 minutos ya no queda nada por avisar.
        assert aviso_pendiente(obtener_test(conn, test_id), ahora + timedelta(minutes=1)) is None


def test_evaluar_reloj_cierra_el_test_vencido(tmp_path):
    db, test_id = _con_test(tmp_path, hace_min=31)
    with conexion(db) as conn:
        accion = evaluar_reloj(conn)
        assert accion is not None and accion[0] == "cerrado"
        test = accion[1]
        assert test["id"] == test_id
        assert test["estado"] == "cerrado"
        assert test["tiempo_s"] == 1800  # congelado en la duración
        # Ya cerrado: no hay nada más que hacer.
        assert evaluar_reloj(conn) is None
        assert hay_test_abierto(conn) is None


def test_evaluar_reloj_avisa_y_no_repite(tmp_path):
    db, test_id = _con_test(tmp_path, hace_min=15)
    with conexion(db) as conn:
        assert evaluar_reloj(conn) == ("aviso", test_id, 15)
        # El flag quedó guardado: la siguiente pasada no vuelve a avisar.
        assert evaluar_reloj(conn) is None
        assert obtener_test(conn, test_id)["aviso_15"] == 1


def test_evaluar_reloj_con_test_en_pausa_o_sin_test(tmp_path):
    db, test_id = _con_test(tmp_path, estado="pausado", hace_min=40)
    with conexion(db) as conn:
        # Pausado con el tiempo agotado: no se cierra mientras dure la pausa.
        assert evaluar_reloj(conn) is None
        assert obtener_test(conn, test_id)["estado"] == "pausado"

    vacia = tmp_path / "vacia.db"
    inicializar(vacia)
    with conexion(vacia) as conn:
        assert evaluar_reloj(conn) is None
