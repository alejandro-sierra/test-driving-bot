"""Acceso a SQLite: esquema, migración de explicacion, deduplicación y estado."""

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from .config import (
    ACTIVA,
    DB_PATH,
    IMAGEN_PENDIENTE,
    IMAGES_DIR,
    SCHEMA_PATH,
)
from .hashing import calcular_hash
from .migraciones import MIGRACIONES


@contextmanager
def conexion(db_path=DB_PATH):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _tabla_existe(conn: sqlite3.Connection, nombre: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (nombre,)
        ).fetchone()
        is not None
    )


def inicializar(db_path=DB_PATH) -> list[str]:
    """Crea el esquema y aplica las migraciones pendientes.

    Devuelve las versiones aplicadas en esta ejecución (vacío si no había nada
    pendiente o si la base es nueva: entonces se registran sin ejecutar).
    """
    with conexion(db_path) as conn:
        base_nueva = not _tabla_existe(conn, "preguntas")
        esquema = SCHEMA_PATH.read_text(encoding="utf-8")
        conn.executescript(esquema)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "  version TEXT PRIMARY KEY,"
            "  aplicada_en TEXT NOT NULL DEFAULT (datetime('now')))"
        )
        registradas = {
            fila[0] for fila in conn.execute("SELECT version FROM schema_migrations")
        }
        pendientes = [m for m in MIGRACIONES if m[0] not in registradas]

        aplicadas: list[str] = []
        if base_nueva:
            for version, _ in pendientes:
                conn.execute(
                    "INSERT INTO schema_migrations (version) VALUES (?)", (version,)
                )
        else:
            for version, funcion in pendientes:
                conn.execute("BEGIN")
                try:
                    funcion(conn)
                    conn.execute(
                        "INSERT INTO schema_migrations (version) VALUES (?)", (version,)
                    )
                    conn.execute("COMMIT")
                except Exception:
                    conn.rollback()
                    raise
                aplicadas.append(version)
            if aplicadas:
                # schema.sql define vistas/objetos que las migraciones pueden
                # haber eliminado: se vuelve a aplicar (todo es IF NOT EXISTS).
                conn.executescript(esquema)
    return aplicadas


def cargar_hashes_sin_imagen(conn: sqlite3.Connection) -> set[str]:
    """Precalcula hashes (enunciado+opciones, sin imagen) de las preguntas existentes."""
    return {
        calcular_hash(
            fila["enunciado"],
            {"a": fila["opcion_a"], "b": fila["opcion_b"], "c": fila["opcion_c"]},
            None,
        )
        for fila in conn.execute(
            "SELECT enunciado, opcion_a, opcion_b, opcion_c FROM preguntas"
        )
    }


def insertar_pregunta(
    conn: sqlite3.Connection,
    *,
    enunciado: str,
    opcion_a: str,
    opcion_b: str,
    opcion_c: str,
    correcta: str,
    imagen_url: str | None = None,
    explicacion: str | None = None,
    fuente_url: str,
    fecha_publicacion: str | None = None,
    activa: int = ACTIVA,
    descargada_en: str | None = None,
    dedup_sin_imagen: bool = False,
    hashes_sin_imagen: set[str] | None = None,
) -> str:
    """Inserta si no existe; devuelve 'insertada' o 'duplicada'."""
    opciones = {"a": opcion_a, "b": opcion_b, "c": opcion_c}
    hash_val = calcular_hash(enunciado, opciones, imagen_url)
    if conn.execute("SELECT 1 FROM preguntas WHERE hash = ?", (hash_val,)).fetchone():
        return "duplicada"

    hash_sin_img = None
    if dedup_sin_imagen:
        # Semilla opcional con formato de imagen distinto: no duplicar
        # preguntas ya presentes aunque la imagen se refiera de otra forma.
        hash_sin_img = calcular_hash(enunciado, opciones, None)
        existentes = (
            hashes_sin_imagen
            if hashes_sin_imagen is not None
            else cargar_hashes_sin_imagen(conn)
        )
        if hash_sin_img in existentes:
            return "duplicada"

    conn.execute(
        """
        INSERT INTO preguntas (
          hash, enunciado, opcion_a, opcion_b, opcion_c, correcta,
          explicacion, imagen_url, fuente_url, fecha_publicacion, activa, descargada_en
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            hash_val,
            enunciado,
            opcion_a,
            opcion_b,
            opcion_c,
            correcta,
            explicacion,
            imagen_url,
            fuente_url,
            fecha_publicacion,
            activa,
            descargada_en or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        ),
    )
    if hash_sin_img is not None and hashes_sin_imagen is not None:
        hashes_sin_imagen.add(hash_sin_img)
    return "insertada"


def fijar_activa(conn: sqlite3.Connection, *, ids=None, fecha_publicacion=None, activa: int) -> int:
    clausulas, params = [], []
    if ids is not None:
        if not ids:
            return 0
        marcas = ",".join("?" for _ in ids)
        clausulas.append(f"id IN ({marcas})")
        params.extend(ids)
    if fecha_publicacion is not None:
        clausulas.append("fecha_publicacion = ?")
        params.append(fecha_publicacion)
    if not clausulas:
        raise ValueError("Indica ids o fecha_publicacion")
    params.append(int(activa))
    cur = conn.execute(
        f"UPDATE preguntas SET activa = ? WHERE {' AND '.join(clausulas)}", params
    )
    return cur.rowcount


def sincronizar_imagenes(
    conn: sqlite3.Connection, images_dir=IMAGES_DIR
) -> int:
    """Activa preguntas con imagen pendiente cuyo fichero ya está en /data/images."""
    filas = conn.execute(
        "SELECT id, imagen_url FROM preguntas WHERE activa = ? AND imagen_url IS NOT NULL",
        (IMAGEN_PENDIENTE,),
    ).fetchall()
    disponibles = [
        (fila["id"],) for fila in filas if (images_dir / fila["imagen_url"]).is_file()
    ]
    if disponibles:
        conn.executemany(
            "UPDATE preguntas SET activa = ? WHERE id = ?",
            [(ACTIVA, pid) for (pid,) in disponibles],
        )
    return len(disponibles)


def estado_imagenes(conn: sqlite3.Connection, images_dir=IMAGES_DIR) -> dict:
    """Recuento de imágenes locales: cuántas hay, cuántas faltan y qué nombres exactos.

    Solo cuenta rutas locales (sin "://"); las URLs remotas nunca tendrán fichero.
    La comparación es exacta, mayúsculas incluidas, igual que hace sincronizar_imagenes.
    """
    filas = conn.execute(
        "SELECT id, activa, imagen_url FROM preguntas "
        "WHERE imagen_url IS NOT NULL AND imagen_url NOT LIKE '%://%'"
    ).fetchall()
    nombres = {fila["imagen_url"] for fila in filas}
    faltantes = sorted(n for n in nombres if not (images_dir / n).is_file())
    sin_fichero = set(faltantes)
    return {
        "refs_local": len(filas),
        "nombres": len(nombres),
        "disponibles": len(nombres) - len(faltantes),
        "faltantes": len(faltantes),
        "faltan_filas": sum(1 for f in filas if f["imagen_url"] in sin_fichero),
        "pendientes": sum(1 for f in filas if f["activa"] == IMAGEN_PENDIENTE),
        "activas_sin_fichero": sum(
            1 for f in filas if f["activa"] == ACTIVA and f["imagen_url"] in sin_fichero
        ),
        "nombres_faltantes": faltantes,
    }


def resumen(db_path=DB_PATH) -> dict:
    with conexion(db_path) as conn:
        total = conn.execute("SELECT COUNT(*) FROM preguntas").fetchone()[0]
        activas = conn.execute(
            "SELECT COUNT(*) FROM preguntas WHERE activa = ?", (ACTIVA,)
        ).fetchone()[0]
        pendientes = conn.execute(
            "SELECT COUNT(*) FROM preguntas WHERE activa = ?", (IMAGEN_PENDIENTE,)
        ).fetchone()[0]
        con_explicacion = conn.execute(
            "SELECT COUNT(*) FROM preguntas WHERE explicacion IS NOT NULL AND explicacion != ''"
        ).fetchone()[0]
        fechas = conn.execute(
            "SELECT MIN(fecha_publicacion), MAX(fecha_publicacion), "
            "COUNT(DISTINCT fecha_publicacion) FROM preguntas"
        ).fetchone()
        return {
            "total": total,
            "activas": activas,
            "desfasadas": total - activas - pendientes,
            "imagen_pendiente": pendientes,
            "con_imagen": conn.execute(
                "SELECT COUNT(*) FROM preguntas WHERE imagen_url IS NOT NULL"
            ).fetchone()[0],
            "con_explicacion": con_explicacion,
            "fecha_min": fechas[0],
            "fecha_max": fechas[1],
            "fechas_distintas": fechas[2],
        }
