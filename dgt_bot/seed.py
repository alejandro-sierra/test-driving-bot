"""Importadores de semillas (sin ejecutar PHP).

Principal: data/data_B.json de donmerendolo/anki-carnet-conducir.
Opcional: JSON incrustado en $preguntas de scraperMysql.php (rachabo/dgt_tests),
leído como literal de cadena PHP sin evaluar código.
"""

import json
import re
from pathlib import Path
from urllib.parse import urlparse

from .config import (
    ACTIVA,
    DESCARTES_LOG,
    FECHA_SEMILLA_ANTIGUA,
    FUENTE_SEMILLA_ANTIGUA,
    IMAGEN_PENDIENTE,
    SEED_B_URL,
)
from .db import cargar_hashes_sin_imagen, insertar_pregunta

_ASIGNACION = re.compile(r"\$preguntas\s*=\s*'")


def extraer_json_de_php(texto: str) -> list:
    """Extrae y decodifica el JSON de $preguntas='...' sin evaluar PHP."""
    match = _ASIGNACION.search(texto)
    if not match:
        raise ValueError("No se encontró la asignación $preguntas = '...'")

    i = match.end()
    while i < len(texto):
        if texto[i] == "\\":
            i += 2  # únicos escapes relevantes en una cadena '...' de PHP
            continue
        if texto[i] == "'":
            break
        i += 1
    else:
        raise ValueError("Cadena $preguntas sin comilla de cierre")

    if not texto[i + 1 :].lstrip().startswith(";"):
        raise ValueError("La asignación de $preguntas no termina en ';'")
    return json.loads(texto[match.end() : i])


def cargar_semilla(*, php: Path | None = None, json_path: Path | None = None) -> list:
    if json_path is not None:
        return json.loads(json_path.read_text(encoding="utf-8"))
    if php is not None:
        return extraer_json_de_php(php.read_text(encoding="utf-8"))
    raise ValueError("Indica --php o --json")


def _registrar_descartes(lineas: list[str]) -> None:
    if not lineas:
        return
    DESCARTES_LOG.parent.mkdir(parents=True, exist_ok=True)
    with DESCARTES_LOG.open("a", encoding="utf-8") as fh:
        for linea in lineas:
            fh.write(linea + "\n")


def _parsear_correct_b(valor) -> str | None:
    """'1 0 0' -> 'a', '0 1 0' -> 'b', '0 0 1' -> 'c'."""
    if not isinstance(valor, str):
        return None
    partes = valor.split()
    if len(partes) != 3 or any(p not in ("0", "1") for p in partes):
        return None
    unos = [i for i, p in enumerate(partes) if p == "1"]
    return "abc"[unos[0]] if len(unos) == 1 else None


def validar_registro_b(reg: dict) -> tuple[dict | None, str | None]:
    if not isinstance(reg, dict):
        return None, "registro no es un objeto"
    enunciado = (reg.get("question") or "").strip()
    if not enunciado:
        return None, "question vacía"
    opciones = {}
    for letra in ("a", "b", "c"):
        texto = (reg.get(f"{letra}.") or "").strip()
        if not texto:
            return None, f"opción {letra}. vacía"
        opciones[letra] = texto
    correcta = _parsear_correct_b(reg.get("correct"))
    if correcta is None:
        return None, f"correct inválido: {reg.get('correct')!r}"

    img = (reg.get("img") or "").strip()
    if img:
        # Solo nombre de fichero: impide escapar de /data/images
        if "/" in img or "\\" in img or img in (".", "..") or ".." in img:
            return None, f"nombre de imagen inválido: {img!r}"
    explicacion = (reg.get("explanation") or "").strip() or None

    return {
        "enunciado": enunciado,
        "opcion_a": opciones["a"],
        "opcion_b": opciones["b"],
        "opcion_c": opciones["c"],
        "correcta": correcta,
        "explicacion": explicacion,
        "imagen_url": img or None,
        "fuente_url": SEED_B_URL,
        "fecha_publicacion": None,
        "activa": IMAGEN_PENDIENTE if img else ACTIVA,
    }, None


def importar_semilla_b(registros: list, conn) -> dict:
    stats = {
        "leidas": len(registros),
        "validas": 0,
        "insertadas": 0,
        "duplicadas": 0,
        "descartadas": 0,
        "con_imagen_pendiente": 0,
        "con_explicacion": 0,
    }
    descartes = []
    for idx, reg in enumerate(registros, 1):
        fila, motivo = validar_registro_b(reg)
        if fila is None:
            stats["descartadas"] += 1
            descartes.append(f"[data_B #{idx}] {motivo}: {str(reg)[:200]}")
            continue
        stats["validas"] += 1
        if fila["imagen_url"]:
            stats["con_imagen_pendiente"] += 1
        if fila["explicacion"]:
            stats["con_explicacion"] += 1
        resultado = insertar_pregunta(conn, **fila)
        stats["insertadas" if resultado == "insertada" else "duplicadas"] += 1
    _registrar_descartes(descartes)
    return stats


def validar_registro(reg: dict) -> tuple[dict | None, str | None]:
    """Valida el formato antiguo de rachabo/dgt_tests (semilla opcional)."""
    if not isinstance(reg, dict):
        return None, "registro no es un objeto"
    enunciado = (reg.get("texto") or "").strip()
    if not enunciado:
        return None, "enunciado vacío"
    respuestas = reg.get("respuestas")
    if not isinstance(respuestas, list) or len(respuestas) != 3:
        return None, f"número de opciones inválido: {len(respuestas) if isinstance(respuestas, list) else 'N/A'}"

    opciones, correctas = {}, []
    for idx, item in enumerate(respuestas):
        if not isinstance(item, dict):
            return None, f"opción {idx} no es un objeto"
        texto_op = (item.get("respuesta") or "").strip()
        if not texto_op:
            return None, f"opción {idx} vacía"
        opciones["abc"[idx]] = texto_op
        if item.get("correcta") is True:
            correctas.append("abc"[idx])
        elif item.get("correcta") is not False:
            return None, f"opción {idx} sin flag correcta booleano"
    if len(correctas) != 1:
        return None, f"se esperaban 1 respuesta correcta, hay {len(correctas)}"

    imagen = (reg.get("imagen") or "").strip() or None
    if imagen is not None:
        parsed = urlparse(imagen)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return None, f"URL de imagen inválida: {imagen!r}"

    return {
        "enunciado": enunciado,
        "opcion_a": opciones["a"],
        "opcion_b": opciones["b"],
        "opcion_c": opciones["c"],
        "correcta": correctas[0],
        "explicacion": None,
        "imagen_url": imagen,  # solo se guarda la URL; nunca se descarga
        "fuente_url": FUENTE_SEMILLA_ANTIGUA,
        "fecha_publicacion": FECHA_SEMILLA_ANTIGUA,
        "activa": ACTIVA,
    }, None


def importar_semilla_antigua(registros: list, conn, *, activa: int = ACTIVA) -> dict:
    stats = {
        "leidas": len(registros),
        "validas": 0,
        "insertadas": 0,
        "duplicadas": 0,
        "descartadas": 0,
        "con_imagen": 0,
    }
    descartes = []
    hashes_sin_imagen = cargar_hashes_sin_imagen(conn)
    for idx, reg in enumerate(registros, 1):
        fila, motivo = validar_registro(reg)
        if fila is None:
            stats["descartadas"] += 1
            descartes.append(f"[rachabo #{idx}] {motivo}: {str(reg)[:200]}")
            continue
        fila["activa"] = activa
        stats["validas"] += 1
        if fila["imagen_url"]:
            stats["con_imagen"] += 1
        resultado = insertar_pregunta(
            conn, dedup_sin_imagen=True, hashes_sin_imagen=hashes_sin_imagen, **fila
        )
        stats["insertadas" if resultado == "insertada" else "duplicadas"] += 1
    _registrar_descartes(descartes)
    return stats
