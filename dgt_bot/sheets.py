"""Vuelca SQLite a Google Sheets (cuenta de servicio).

Cada pestaña se reescribe entera (resize + update en A1): así no se añaden
filas duplicadas. Si falta credencial o id, se omite y SQLite sigue siendo la
fuente de verdad; si falla, el bot sigue funcionando.
"""

import logging
from pathlib import Path

from .db import conexion

log = logging.getLogger(__name__)

# (pestaña, consulta): la vista de preguntas y el histórico de tests.
SQL_ESTADISTICAS = "SELECT * FROM estadisticas"
SQL_TESTS = "SELECT * FROM tests ORDER BY id"


def leer_filas(db_path, sql: str) -> tuple[list[str], list[list]]:
    with conexion(db_path) as conn:
        cur = conn.execute(sql)
        columnas = [d[0] for d in cur.description]
        filas = [
            ["" if valor is None else valor for valor in fila]
            for fila in cur.fetchall()
        ]
    return columnas, filas


def leer_estadisticas(db_path) -> tuple[list[str], list[list]]:
    return leer_filas(db_path, SQL_ESTADISTICAS)


def leer_tests(db_path) -> tuple[list[str], list[list]]:
    return leer_filas(db_path, SQL_TESTS)


def _volcar_pestanas(
    libro, db_path, hojas: list[tuple[str, str]]
) -> dict[str, int]:
    import gspread

    conteo: dict[str, int] = {}
    for titulo, sql in hojas:
        columnas, filas = leer_filas(db_path, sql)
        try:
            ws = libro.worksheet(titulo)
        except gspread.WorksheetNotFound:
            ws = libro.add_worksheet(
                title=titulo, rows=max(100, len(filas) + 1), cols=len(columnas)
            )
        valores = [columnas, *filas]
        ws.resize(rows=len(valores), cols=len(columnas))
        ws.update(values=valores, range_name="A1")
        conteo[titulo] = len(filas)
        log.info("Vuelco a Google Sheets: %d filas en '%s'", len(filas), titulo)
    return conteo


def volcar_hojas(
    *,
    db_path,
    credencial: str | Path | None,
    spreadsheet_id: str | None,
    hoja: str = "estadisticas",
    hoja_tests: str = "tests",
) -> dict[str, int]:
    """Vuelca las pestañas `hoja` y `hoja_tests`; dict con sus filas.

    Devuelve {} (y no toca Google) si no está configurado.
    """
    if not credencial or not spreadsheet_id:
        log.info("Google Sheets no configurado; se omite el vuelco (SQLite manda).")
        return {}
    ruta = Path(credencial)
    if not ruta.is_file():
        raise FileNotFoundError(f"Credencial de servicio no encontrada: {ruta}")

    import gspread

    gc = gspread.service_account(filename=str(ruta))
    libro = gc.open_by_key(spreadsheet_id)
    return _volcar_pestanas(
        libro, db_path, [(hoja, SQL_ESTADISTICAS), (hoja_tests, SQL_TESTS)]
    )
