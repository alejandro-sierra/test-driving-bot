from pathlib import Path
from types import SimpleNamespace

import pytest

from dgt_bot.bot import SoloMiChat, es_imagen_local, ruta_imagen, texto_pregunta
from dgt_bot.db import conexion, inicializar, insertar_pregunta
from dgt_bot.sheets import leer_estadisticas

CHAT = 123456


def test_filtro_solo_mi_chat():
    f = SoloMiChat(CHAT)
    assert f.filter(SimpleNamespace(effective_chat=SimpleNamespace(id=CHAT)))
    assert not f.filter(SimpleNamespace(effective_chat=SimpleNamespace(id=999)))
    assert not f.filter(SimpleNamespace(effective_chat=None))


def test_imagen_local_solo_nombre():
    assert es_imagen_local("6288.jpg")
    assert not es_imagen_local("http://revista.dgt.es/Galerias/test/N-244/P1.jpg")
    assert not es_imagen_local(None)


def test_texto_pregunta_incluye_enlace_imagen_y_escapea_html():
    fila = {
        "enunciado": "¿Qué dice <A>?",
        "opcion_a": "Sí",
        "opcion_b": "No",
        "opcion_c": "Tal vez",
        "imagen_url": "6288.jpg",
    }
    prog = {"respondidas": 0, "bloque_actual": 1}
    texto = texto_pregunta(fila, prog)
    assert "&lt;A&gt;" in texto
    assert "Pregunta 1/120" in texto
    assert "Imagen: 6288.jpg" in texto


def test_ruta_imagen(tmp_path):
    ajustes = SimpleNamespace(images_dir=tmp_path)
    assert ruta_imagen(ajustes, "6288.jpg") is None
    (tmp_path / "6288.jpg").write_bytes(b"fake")
    assert ruta_imagen(ajustes, "6288.jpg") == tmp_path / "6288.jpg"
    assert ruta_imagen(ajustes, "https://ejemplo.org/x.jpg") is None


def test_vista_estadisticas_incluye_explicacion_no_pero_activas(tmp_path):
    db = tmp_path / "t.db"
    inicializar(db)
    with conexion(db) as conn:
        insertar_pregunta(
            conn,
            enunciado="Activa",
            opcion_a="A", opcion_b="B", opcion_c="C", correcta="b",
            explicacion="Porque sí", activa=1, fuente_url="https://example.org",
        )
        insertar_pregunta(
            conn,
            enunciado="Pendiente",
            opcion_a="A", opcion_b="B", opcion_c="C", correcta="b",
            imagen_url="1.jpg", activa=2, fuente_url="https://example.org",
        )
    columnas, filas = leer_estadisticas(db)
    assert "estado" in columnas and "explicacion" not in columnas
    assert len(filas) == 1
    assert filas[0][columnas.index("estado")] == "nueva"
