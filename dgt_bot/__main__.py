"""CLI: python -m dgt_bot <comando>."""

import argparse
import json
import sys
from pathlib import Path

from .config import (
    ACTIVA,
    DB_PATH,
    DESFASADA,
    FECHA_SEMILLA_ANTIGUA,
    IMAGEN_PENDIENTE,
    SEED_B_PATH,
)
from .db import (
    conexion,
    estado_imagenes,
    fijar_activa,
    inicializar,
    resumen,
    sincronizar_imagenes,
)
from .scraper import RobotsError, ejecutar_descarga
from .seed import cargar_semilla, importar_semilla_antigua, importar_semilla_b
from .sheets import volcar_hojas


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Bot examen B")
    sub = parser.add_subparsers(dest="comando", required=True)

    sub.add_parser("init-db", help="Crea el esquema SQLite (y migra explicacion)")

    p_seed = sub.add_parser("importar-semilla", help="Importa la semilla principal data_B.json")
    p_seed.add_argument("--json", default=str(SEED_B_PATH))

    p_anti = sub.add_parser("importar-antiguas", help="Opcional: semilla rachabo/dgt_tests sin duplicar")
    p_anti.add_argument("--php", help="Ruta a scraperMysql.php")
    p_anti.add_argument("--json", default=str(Path("semilla/preguntas_2013_2018.json")))
    p_anti.add_argument("--activa", type=int, choices=(0, 1), default=ACTIVA)

    sub.add_parser("sync-imagenes", help="Activa preguntas cuyo fichero de imagen ya está en /data/images")
    p_desc = sub.add_parser("descargar", help="Fase 1 (pendiente mientras revista.dgt.es devuelva 503)")
    p_desc.add_argument("--max-paginas", type=int, default=None)

    p_des = sub.add_parser("desactivar-antiguas", help="Marca como desfasadas las 2013-2018")
    p_act = sub.add_parser("activar-antiguas", help="Reactiva las 2013-2018 (si tienen imagen, queda pendiente)")

    for nombre in ("desactivar", "activar"):
        p = sub.add_parser(nombre, help=f"{nombre} preguntas por id")
        p.add_argument("ids", nargs="+", type=int)

    sub.add_parser("informe", help="Resumen de la base de datos")
    sub.add_parser("volcar-sheets", help="Vuelca manualmente las hojas estadisticas y tests")
    sub.add_parser("bot", help="Arranca el bot por long polling")

    args = parser.parse_args(argv)
    aplicadas = inicializar()

    if args.comando == "init-db":
        print(f"Esquema listo en {DB_PATH}")
        for version in aplicadas:
            print(f"Migración aplicada: {version}")
        return 0

    if args.comando == "importar-semilla":
        registros = json.loads(Path(args.json).read_text(encoding="utf-8"))
        with conexion() as conn:
            stats = importar_semilla_b(registros, conn)
        print("=== Semilla principal (data_B.json) ===")
        for clave, valor in stats.items():
            print(f"{clave}: {valor}")
        return 0

    if args.comando == "importar-antiguas":
        registros = cargar_semilla(
            php=Path(args.php) if args.php else None,
            json_path=None if args.php else Path(args.json),
        )
        with conexion() as conn:
            stats = importar_semilla_antigua(registros, conn, activa=args.activa)
        print(f"=== Semilla opcional rachabo ({FECHA_SEMILLA_ANTIGUA}) ===")
        for clave, valor in stats.items():
            print(f"{clave}: {valor}")
        return 0

    if args.comando == "sync-imagenes":
        with conexion() as conn:
            n = sincronizar_imagenes(conn)
        print(f"{n} preguntas activadas al encontrar su imagen")
        return 0

    if args.comando == "descargar":
        try:
            informe = ejecutar_descarga(max_paginas=args.max_paginas)
        except RobotsError as exc:
            print(f"DETENIDO: {exc}", file=sys.stderr)
            return 2
        print(informe.resumen())
        return 0

    if args.comando in ("desactivar-antiguas", "activar-antiguas"):
        activa = DESFASADA if args.comando == "desactivar-antiguas" else ACTIVA
        with conexion() as conn:
            n = fijar_activa(conn, fecha_publicacion=FECHA_SEMILLA_ANTIGUA, activa=activa)
        print(f"{n} preguntas {FECHA_SEMILLA_ANTIGUA} → activa={activa}")
        return 0

    if args.comando in ("desactivar", "activar"):
        activa = DESFASADA if args.comando == "desactivar" else ACTIVA
        with conexion() as conn:
            n = fijar_activa(conn, ids=args.ids, activa=activa)
        print(f"{n} preguntas → activa={activa}")
        return 0

    if args.comando == "informe":
        for clave, valor in resumen().items():
            print(f"{clave}: {valor}")
        with conexion() as conn:
            img = estado_imagenes(conn)
        print("--- imágenes locales en IMAGES_DIR ---")
        for clave in (
            "refs_local",
            "nombres",
            "disponibles",
            "faltantes",
            "faltan_filas",
            "pendientes",
            "activas_sin_fichero",
        ):
            print(f"{clave}: {img[clave]}")
        if img["nombres_faltantes"]:
            muestra = ", ".join(img["nombres_faltantes"][:5])
            print(f"faltan (ejemplo): {muestra}…")
        return 0

    if args.comando == "volcar-sheets":
        import os

        conteo = volcar_hojas(
            db_path=DB_PATH,
            credencial=os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE"),
            spreadsheet_id=os.getenv("GOOGLE_SPREADSHEET_ID"),
            hoja=os.getenv("GOOGLE_SHEET_NAME", "estadisticas"),
        )
        if not conteo:
            print("Google Sheets no configurado; no se volcó nada.")
        else:
            for titulo, n in conteo.items():
                print(f"{titulo}: {n} filas")
        return 0

    if args.comando == "bot":
        from .bot import ejecutar_bot

        ejecutar_bot()
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
