"""Vuelco a Google Sheets: dos pestañas, reescritura sin duplicar y omisión."""

import sys
import types
from types import SimpleNamespace

import pytest

from dgt_bot.tareas import programar_vuelco
from dgt_bot.db import conexion, inicializar, insertar_pregunta
from dgt_bot.sheets import leer_estadisticas, leer_tests, volcar_hojas


class _Hoja:
    def __init__(self, title):
        self.title = title
        self.resizes = []
        self.updates = []

    def resize(self, rows, cols):
        self.resizes.append((rows, cols))

    def update(self, values, range_name):
        self.updates.append((values, range_name))


class _Libro:
    def __init__(self, existentes=()):
        self.hojas = {titulo: _Hoja(titulo) for titulo in existentes}
        self.creadas = []

    def worksheet(self, titulo):
        if titulo not in self.hojas:
            raise _NoExiste(titulo)
        return self.hojas[titulo]

    def add_worksheet(self, title, rows, cols):
        hoja = _Hoja(title)
        self.hojas[title] = hoja
        self.creadas.append((title, rows, cols))
        return hoja


class _NoExiste(Exception):
    """Sustituye a gspread.WorksheetNotFound dentro del doble falso."""


@pytest.fixture
def libro_falso(monkeypatch):
    """gspread de mentira: registra creaciones, resize y updates."""
    libro = _Libro(existentes=("estadisticas",))  # la de stats ya existe
    modulo = types.ModuleType("gspread")
    modulo.WorksheetNotFound = _NoExiste
    modulo.service_account = lambda filename: SimpleNamespace(
        open_by_key=lambda key: libro
    )
    monkeypatch.setitem(sys.modules, "gspread", modulo)
    return libro


def _base(tmp_path, nombre="t.db"):
    db = tmp_path / nombre
    inicializar(db)
    with conexion(db) as conn:
        insertar_pregunta(
            conn,
            enunciado="Pregunta",
            opcion_a="A",
            opcion_b="B",
            opcion_c="C",
            correcta="b",
            fuente_url="https://example.org/q",
            activa=1,
        )
        conn.execute(
            "INSERT INTO tests (estado, creado_en, cerrado_en, aciertos, fallos,"
            " sin_responder, tiempo_s, resultado) VALUES"
            " ('cerrado', '2026-12-24 10:00:00', '2026-12-24 10:30:00',"
            " 28, 2, 0, 1800, 'apto')"
        )
    return db


def _credencial(tmp_path):
    ruta = tmp_path / "sa.json"
    ruta.write_text("{}", encoding="utf-8")
    return ruta


def test_leer_estadisticas_y_tests(tmp_path):
    db = _base(tmp_path)
    columnas, filas = leer_estadisticas(db)
    assert "estado" in columnas and len(filas) == 1

    columnas, filas = leer_tests(db)
    assert "resultado" in columnas and "sin_responder" in columnas
    assert len(filas) == 1
    assert filas[0][columnas.index("resultado")] == "apto"


def test_volcar_las_dos_pestanas_crea_la_que_falta(tmp_path, libro_falso):
    db = _base(tmp_path)
    conteo = volcar_hojas(
        db_path=db,
        credencial=_credencial(tmp_path),
        spreadsheet_id="CLAVE",
        hoja="estadisticas",
    )

    # Una fila de datos en cada pestaña.
    assert conteo == {"estadisticas": 1, "tests": 1}
    # La de estadisticas ya estaba; la de tests se creó.
    assert [c[0] for c in libro_falso.creadas] == ["tests"]

    valores, rango = libro_falso.hojas["tests"].updates[-1]
    assert rango == "A1"
    assert valores[0][0] == "id"  # cabecera
    assert len(valores) == 2  # cabecera + 1 test, sin filas huérfanas
    assert valores[1][valores[0].index("resultado")] == "apto"
    # El resize cubre exactamente lo que se escribe.
    assert libro_falso.hojas["tests"].resizes[-1] == (2, len(valores[0]))


def test_volver_a_volcar_no_duplica_filas(tmp_path, libro_falso):
    db = _base(tmp_path)
    kwargs = dict(
        db_path=db,
        credencial=_credencial(tmp_path),
        spreadsheet_id="CLAVE",
        hoja="estadisticas",
    )
    volcar_hojas(**kwargs)
    conteo = volcar_hojas(**kwargs)  # cierre del test y luego las 23:55

    assert conteo["tests"] == 1
    valores = libro_falso.hojas["tests"].updates[-1][0]
    assert len(valores) == 2  # sigue habiendo cabecera + 1 test


def test_sin_configurar_no_toca_google(tmp_path, libro_falso):
    db = _base(tmp_path)
    assert volcar_hojas(db_path=db, credencial=None, spreadsheet_id=None) == {}
    assert volcar_hojas(
        db_path=db, credencial=str(_credencial(tmp_path)), spreadsheet_id=None
    ) == {}
    assert libro_falso.creadas == []
    assert libro_falso.hojas["estadisticas"].updates == []


def test_credencial_inexistente_falla_sin_romper_la_base(tmp_path, libro_falso):
    db = _base(tmp_path)
    with pytest.raises(FileNotFoundError, match="Credencial"):
        volcar_hojas(
            db_path=db,
            credencial=str(tmp_path / "no-existe.json"),
            spreadsheet_id="CLAVE",
        )
    # SQLite no se toca.
    with conexion(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM tests").fetchone()[0] == 1


class _Cola:
    def __init__(self):
        self.llamadas = []

    def run_once(self, callback, when, name):
        self.llamadas.append((when, name))


def test_programar_vuelco_solo_si_hoja_configurada():
    sin = SimpleNamespace(
        bot_data={"ajustes": SimpleNamespace(credencial_google=None, spreadsheet_id=None)},
        job_queue=_Cola(),
    )
    programar_vuelco(sin, "cierre_1")
    assert sin.job_queue.llamadas == []

    con = SimpleNamespace(
        bot_data={
            "ajustes": SimpleNamespace(
                credencial_google="/app/credentials/sa.json",
                spreadsheet_id="CLAVE",
            )
        },
        job_queue=_Cola(),
    )
    programar_vuelco(con, "cierre_1")
    assert con.job_queue.llamadas == [(0, "sheets_cierre_1")]
