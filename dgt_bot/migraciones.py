"""Migraciones de SQLite: se aplican en orden y quedan en `schema_migrations`.

Reglas:

- `schema.sql` es la **fuente única** de tablas, índices y vistas. Una migración
  que quiera cambiar una vista la elimina (`DROP VIEW`) y, al terminar,
  `inicializar()` vuelve a aplicar `schema.sql` para recrearla con la definición
  nueva. Así no se duplica el texto de la vista y no puede haber desajustes.
- Cada migración corre en una transacción junto con su registro: o se aplica
  entera y se anota, o no queda nada a medias.
- En una base recién creada no se ejecutan (el esquema ya trae el estado final);
  solo se registran como aplicadas.
"""

import sqlite3
from collections.abc import Callable

Migracion = tuple[str, Callable[[sqlite3.Connection], None]]


def _columnas(conn: sqlite3.Connection, tabla: str) -> set[str]:
    return {fila["name"] for fila in conn.execute(f"PRAGMA table_info({tabla})")}


def _m000_explicacion(conn: sqlite3.Connection) -> None:
    """Migra bases antiguas que no tienen la columna preguntas.explicacion."""
    if "explicacion" not in _columnas(conn, "preguntas"):
        conn.execute("ALTER TABLE preguntas ADD COLUMN explicacion TEXT")


def _m001_recrear_vista_estadisticas(conn: sqlite3.Connection) -> None:
    """La vista pasa a incluir preguntas desfasadas con historial y su estado.

    El `CREATE` lo aporta schema.sql: esta migración solo elimina la definición
    antigua para que el esquema la vuelva a crear (ver docstring del módulo).
    """
    conn.execute("DROP VIEW IF EXISTS estadisticas")


def _m002_modo_examen(conn: sqlite3.Connection) -> None:
    """Tablas `tests` y `test_preguntas`, y `test_id` en `respuestas`.

    El esquema nuevo ya las trae; aquí solo se añade la columna a las bases
    antiguas. Las respuestas previas quedan con test_id = NULL y su historial
    intacto.
    """
    if "test_id" not in _columnas(conn, "respuestas"):
        conn.execute(
            "ALTER TABLE respuestas ADD COLUMN test_id INTEGER REFERENCES tests(id)"
        )


def _m003_preguntas_saltadas(conn: sqlite3.Connection) -> None:
    """`test_preguntas.saltada`: marca las que el usuario saltó en el test."""
    existe = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'test_preguntas'"
    ).fetchone()
    if existe is None:
        return  # schema.sql la crea ya con la columna
    if "saltada" not in _columnas(conn, "test_preguntas"):
        conn.execute(
            "ALTER TABLE test_preguntas ADD COLUMN saltada INTEGER NOT NULL DEFAULT 0"
        )


MIGRACIONES: list[Migracion] = [
    ("000_explicacion", _m000_explicacion),
    ("001_recrear_vista_estadisticas", _m001_recrear_vista_estadisticas),
    ("002_modo_examen", _m002_modo_examen),
    ("003_preguntas_saltadas", _m003_preguntas_saltadas),
]
