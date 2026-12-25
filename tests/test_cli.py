"""CLI `python -m dgt_bot`: comandos sobre una base temporal."""

import io
from contextlib import redirect_stdout

import pytest

from dgt_bot import __main__ as cli
from dgt_bot.db import conexion as conexion_real


@pytest.fixture
def cli_tmp(tmp_path, monkeypatch):
    """Redirige la CLI (inicializar/conexión/resumen) a una base temporal."""
    from dgt_bot import db as db_mod

    db = tmp_path / "t.db"
    images = tmp_path / "images"
    images.mkdir()
    monkeypatch.setattr(cli, "DB_PATH", db)
    monkeypatch.setattr(cli, "inicializar", lambda *a, **k: db_mod.inicializar(db))
    monkeypatch.setattr(cli, "conexion", lambda *a, **k: conexion_real(db))
    monkeypatch.setattr(cli, "resumen", lambda *a, **k: db_mod.resumen(db))
    monkeypatch.setattr(cli, "sincronizar_imagenes", lambda conn: 0)
    monkeypatch.setattr(cli, "estado_imagenes", lambda conn: {
        "refs_local": 0, "nombres": 0, "disponibles": 0, "faltantes": 0,
        "faltan_filas": 0, "pendientes": 0, "activas_sin_fichero": 0,
        "nombres_faltantes": [],
    })
    return db


def ejecutar(argv) -> str:
    salida = io.StringIO()
    with redirect_stdout(salida):
        codigo = cli.main(argv)
    assert codigo == 0
    return salida.getvalue()


def test_cli_init_db(cli_tmp):
    texto = ejecutar(["init-db"])
    assert "Esquema listo" in texto
    assert cli_tmp.exists()


def test_cli_importar_semilla(cli_tmp):
    texto = ejecutar(["importar-semilla"])
    assert "Semilla principal" in texto
    assert "insertadas: 2945" in texto
    with conexion_real(cli_tmp) as conn:
        assert conn.execute("SELECT COUNT(*) FROM preguntas").fetchone()[0] == 2945


def test_cli_desactivar_y_activar(cli_tmp):
    ejecutar(["importar-semilla"])
    texto = ejecutar(["desactivar", "1", "2"])
    assert "2 preguntas → activa=0" in texto
    texto = ejecutar(["activar", "1"])
    assert "1 preguntas → activa=1" in texto  # el CLI no conjuga
    with conexion_real(cli_tmp) as conn:
        estados = dict(
            conn.execute("SELECT id, activa FROM preguntas WHERE id IN (1, 2)")
        )
    assert estados == {1: 1, 2: 0}


def test_cli_sync_imagenes(cli_tmp):
    texto = ejecutar(["sync-imagenes"])
    assert "0 preguntas activadas" in texto


def test_cli_informe(cli_tmp):
    texto = ejecutar(["informe"])
    assert "total: 0" in texto
    assert "imágenes locales" in texto


def test_cli_volcar_sheets_sin_configurar(cli_tmp, capsys):
    codigo = cli.main(["volcar-sheets"])
    assert codigo == 0
    assert "no se volcó nada" in capsys.readouterr().out


def test_cli_comando_inexistente_sistema(tmp_path):
    with pytest.raises(SystemExit):
        cli.main(["eso-no-existe"])
