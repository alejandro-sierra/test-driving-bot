"""Normalización y hash de deduplicación compartido por semilla y descargador."""

import hashlib
import json
import re
import unicodedata


def normalizar(texto: str | None) -> str:
    if not texto:
        return ""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", texto)).strip().casefold()


def normalizar_url_imagen(url: str | None) -> str:
    """Conserva la ruta (sensible a mayúsculas) y solo normaliza espacios."""
    return normalizar(url) if url else ""


def calcular_hash(
    enunciado: str,
    opciones: dict[str, str],
    imagen_url: str | None = None,
) -> str:
    """SHA-256 de enunciado + opciones A/B/C + URL de imagen normalizados."""
    payload = [
        normalizar(enunciado),
        [normalizar(opciones.get(letra)) for letra in ("a", "b", "c")],
        normalizar_url_imagen(imagen_url),
    ]
    serializado = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(serializado.encode("utf-8")).hexdigest()
