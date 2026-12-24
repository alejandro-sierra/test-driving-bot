"""Fase 3: vuelca la vista estadisticas a Google Sheets (cuenta de servicio).

Reescribe la misma hoja (resize + update en A1), sin añadir filas duplicadas.
Si falla, el bot sigue funcionando con SQLite como fuente de verdad.
"""

import logging
from pathlib import Path

from .db import conexion

log = logging.getLogger(__name__)


def leer_estadisticas(db_path) -> tuple[list[str], list[list]]:
    with conexion(db_path) as conn:
        cur = conn.execute("SELECT * FROM estadisticas")
        columnas = [d[0] for d in cur.description]
        filas = []
        for fila in cur.fetchall():
            filas.append(["" if v is None else v for v in fila])
    return columnas, filas


def volcar_estadisticas(
    *,
    db_path,
    credencial: str | Path | None,
    spreadsheet_id: str | None,
    hoja: str = "estadisticas",
) -> int:
    """Devuelve el número de filas de datos volcadas."""
    columnas, filas = leer_estadisticas(db_path)
    if not credencial or not spreadsheet_id:
        log.info("Google Sheets no configurado; se omite el vuelco (SQLite manda).")
        return 0
    ruta = Path(credencial)
    if not ruta.is_file():
        raise FileNotFoundError(f"Credencial de servicio no encontrada: {ruta}")

    import gspread

    gc = gspread.service_account(filename=str(ruta))
    libro = gc.open_by_key(spreadsheet_id)
    try:
        ws = libro.worksheet(hoja)
    except gspread.WorksheetNotFound:
        ws = libro.add_worksheet(title=hoja, rows=max(100, len(filas) + 1), cols=len(columnas))
    valores = [columnas, *filas]
    ws.resize(rows=len(valores), cols=len(columnas))
    ws.update(values=valores, range_name="A1")
    log.info("Vuelco a Google Sheets completado: %d filas en '%s'", len(filas), hoja)
    return len(filas)
