from dgt_bot.config import ACTIVA, IMAGEN_PENDIENTE
from dgt_bot.db import conexion, estado_imagenes, inicializar, insertar_pregunta


def _add(conn, enunciado, imagen=None, activa=ACTIVA):
    insertar_pregunta(
        conn,
        enunciado=enunciado,
        opcion_a="A",
        opcion_b="B",
        opcion_c="C",
        correcta="b",
        imagen_url=imagen,
        fuente_url="https://example.org/test",
        activa=activa,
    )


def test_recuento_imagenes_disponibles_y_faltantes(tmp_path):
    db = tmp_path / "t.db"
    images = tmp_path / "images"
    images.mkdir()
    inicializar(db)
    with conexion(db) as conn:
        _add(conn, "con foto presente", imagen="6288.jpg", activa=IMAGEN_PENDIENTE)
        _add(conn, "con foto presente otra", imagen="6288.jpg", activa=IMAGEN_PENDIENTE)
        _add(conn, "sin foto", imagen="10977.JPG", activa=IMAGEN_PENDIENTE)
        _add(conn, "url remota", imagen="http://revista.dgt.es/x.jpg")
        _add(conn, "sin imagen", imagen=None)
    (images / "6288.jpg").write_bytes(b"fake")

    with conexion(db) as conn:
        img = estado_imagenes(conn, images)

    assert img["refs_local"] == 3  # la URL remota y la sin imagen no cuentan
    assert img["nombres"] == 2  # 6288.jpg y 10977.JPG (compartida entre dos filas)
    assert img["disponibles"] == 1
    assert img["faltantes"] == 1
    assert img["faltan_filas"] == 1
    assert img["pendientes"] == 3
    assert img["activas_sin_fichero"] == 0
    assert img["nombres_faltantes"] == ["10977.JPG"]


def test_detecta_activas_sin_fichero_y_mayusculas_exactas(tmp_path):
    db = tmp_path / "t.db"
    images = tmp_path / "images"
    images.mkdir()
    inicializar(db)
    with conexion(db) as conn:
        _add(conn, "activa sin fichero", imagen="10977.JPG", activa=ACTIVA)
        _add(conn, "pendiente", imagen="8119.JPG", activa=IMAGEN_PENDIENTE)

    with conexion(db) as conn:
        img = estado_imagenes(conn, images)
    assert img["activas_sin_fichero"] == 1
    assert img["faltantes"] == 2

    # Solo la mayúscula exacta activa la pregunta: 8119.jpg no sirve para 8119.JPG
    (images / "8119.jpg").write_bytes(b"fake")
    with conexion(db) as conn:
        img = estado_imagenes(conn, images)
    assert img["disponibles"] == 0
    assert img["nombres_faltantes"] == ["10977.JPG", "8119.JPG"]
