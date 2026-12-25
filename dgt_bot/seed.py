"""Importador de la semilla principal data_B.json (sin ejecutar PHP)."""

from .config import (
    ACTIVA,
    DESCARTES_LOG,
    IMAGEN_PENDIENTE,
    SEED_B_URL,
)
from .db import insertar_pregunta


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
