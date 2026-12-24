import json
from pathlib import Path

import pytest

from dgt_bot.config import (
    ACTIVA,
    FECHA_SEMILLA_ANTIGUA,
    FUENTE_SEMILLA_ANTIGUA,
    IMAGEN_PENDIENTE,
    SEED_B_PATH,
)
from dgt_bot.db import conexion, inicializar, sincronizar_imagenes
from dgt_bot.seed import (
    extraer_json_de_php,
    importar_semilla_antigua,
    importar_semilla_b,
    validar_registro,
    validar_registro_b,
)

PHP_MIN = """<?php
$servername = "localhost"; // no debe ejecutarse
$preguntas='[
  {"imagen": "http:\\/\\/revista.dgt.es\\/Galerias\\/test\\/N-244\\/Test244-P1.jpg",
   "texto": "¿Cuál es la velocidad mínima en autovía?",
   "respuestas": [
     {"respuesta": "40 km\\/h", "correcta": false},
     {"respuesta": "60 km\\/h", "correcta": true},
     {"respuesta": "80 km\\/h", "correcta": false}
   ]}
]';
echo "esto no se ejecuta";
?>
"""

REG_B = {
    "img": "6288.jpg",
    "question": "¿Qué permite el arcén?",
    "a.": "Hablar por teléfono.",
    "b.": "Adelantar.",
    "c.": "Inmovilizar por avería.",
    "explanation": "Solo por emergencia o avería.",
    "correct": "0 0 1",
}


def test_extrae_json_sin_ejecutar_php():
    datos = extraer_json_de_php(PHP_MIN)
    assert len(datos) == 1
    assert datos[0]["texto"] == "¿Cuál es la velocidad mínima en autovía?"


def test_semilla_principal_archivo():
    datos = json.loads(SEED_B_PATH.read_text(encoding="utf-8"))
    assert len(datos) == 2947
    assert all(set(d) == set(REG_B) for d in datos)


@pytest.mark.parametrize("correct,esperada", [("1 0 0", "a"), ("0 1 0", "b"), ("0 0 1", "c")])
def test_correct_b(correct, esperada):
    fila, motivo = validar_registro_b({**REG_B, "correct": correct})
    assert motivo is None and fila["correcta"] == esperada


def test_valida_semilla_b_imagen_pendiente_y_explicacion():
    fila, motivo = validar_registro_b(REG_B)
    assert motivo is None
    assert fila["imagen_url"] == "6288.jpg"  # solo nombre, no se descarga
    assert fila["activa"] == IMAGEN_PENDIENTE
    assert fila["explicacion"] == "Solo por emergencia o avería."
    assert fila["fecha_publicacion"] is None
    assert fila["fuente_url"].endswith("data/data_B.json")


@pytest.mark.parametrize(
    "cambio",
    [
        {"correct": "1 1 0"},
        {"correct": "2 0 0"},
        {"img": "../otra/6288.jpg"},
        {"c.": ""},
        {"question": ""},
    ],
)
def test_descarta_semilla_b_incompleta_o_insegura(cambio):
    fila, motivo = validar_registro_b({**REG_B, **cambio})
    assert fila is None and motivo


def test_importa_principal_y_sincroniza_imagenes(tmp_path):
    db = tmp_path / "test.db"
    images = tmp_path / "images"
    images.mkdir()
    inicializar(db)
    with conexion(db) as conn:
        stats = importar_semilla_b([REG_B, {**REG_B, "question": "Otra pregunta"}], conn)
    assert stats["insertadas"] == 2
    assert stats["descartadas"] == 0
    assert stats["con_imagen_pendiente"] == 2
    with conexion(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM preguntas WHERE activa = ?", (IMAGEN_PENDIENTE,)).fetchone()[0] == 2
        assert sincronizar_imagenes(conn, images) == 0
        (images / "6288.jpg").write_bytes(b"fake")
        assert sincronizar_imagenes(conn, images) == 2
        assert conn.execute("SELECT activa FROM preguntas").fetchone()[0] == ACTIVA


def test_semilla_opcional_rachabo_marca_antigua_y_no_duplica(tmp_path):
    db = tmp_path / "test.db"
    inicializar(db)
    reg = extraer_json_de_php(PHP_MIN)
    with conexion(db) as conn:
        assert importar_semilla_b([REG_B], conn)["insertadas"] == 1
        igual_que_principal = {
            "texto": REG_B["question"],
            "imagen": "http://revista.dgt.es/Galerias/test/N-244/Otra.jpg",
            "respuestas": [
                {"respuesta": REG_B["a."], "correcta": False},
                {"respuesta": REG_B["b."], "correcta": False},
                {"respuesta": REG_B["c."], "correcta": True},
            ],
        }
        stats = importar_semilla_antigua([reg[0], igual_que_principal], conn)
    assert stats["insertadas"] == 1
    assert stats["duplicadas"] == 1
    with conexion(db) as conn:
        fila = conn.execute(
            "SELECT fecha_publicacion, fuente_url, explicacion FROM preguntas "
            "WHERE imagen_url LIKE 'http%'"
        ).fetchone()
        assert (fila["fecha_publicacion"], fila["fuente_url"], fila["explicacion"]) == (
            FECHA_SEMILLA_ANTIGUA, FUENTE_SEMILLA_ANTIGUA, None
        )
