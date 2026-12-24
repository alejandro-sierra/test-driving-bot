"""Fechas en hora local Europe/Madrid y UTC para respuestas."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

ZONA_MADRID = ZoneInfo("Europe/Madrid")


def hoy() -> str:
    """YYYY-MM-DD en Europe/Madrid (columna respuestas.dia)."""
    return datetime.now(ZONA_MADRID).strftime("%Y-%m-%d")


def ahora_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
