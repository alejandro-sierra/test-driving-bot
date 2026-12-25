"""Configuración en caliente del bot (token, chat, rutas y Sheets)."""

import os
from dataclasses import dataclass
from pathlib import Path

from telegram import Update
from telegram.ext.filters import BaseFilter

from .config import DB_PATH, IMAGES_DIR


@dataclass(frozen=True)
class Ajustes:
    token: str
    chat_id: int
    db_path: Path = DB_PATH
    images_dir: Path = IMAGES_DIR
    credencial_google: str | None = None
    spreadsheet_id: str | None = None
    hoja_sheets: str = "estadisticas"

    @classmethod
    def desde_entorno(cls) -> "Ajustes":
        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
        if not token or not chat_id:
            raise RuntimeError("Faltan TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID en .env")
        return cls(
            token=token,
            chat_id=int(chat_id),
            db_path=Path(os.getenv("DB_PATH", str(DB_PATH))),
            images_dir=Path(os.getenv("IMAGES_DIR", str(IMAGES_DIR))),
            credencial_google=os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE") or None,
            spreadsheet_id=os.getenv("GOOGLE_SPREADSHEET_ID") or None,
            hoja_sheets=os.getenv("GOOGLE_SHEET_NAME", "estadisticas"),
        )


class SoloMiChat(BaseFilter):
    def __init__(self, chat_id: int):
        self.chat_id = chat_id

    def filter(self, update: Update) -> bool:
        return bool(update.effective_chat and update.effective_chat.id == self.chat_id)
