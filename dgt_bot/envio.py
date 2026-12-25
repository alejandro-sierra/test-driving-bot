"""Envío de mensajes al chat: fotos con texto de pie, teclados y cierre.

Todo lo que toca Telegram pero no decide lógica de negocio vive aquí, para
que los módulos de comandos y de tareas no se mezclen entre sí.
"""

import html
import logging
from pathlib import Path

from telegram import InputFile
from telegram.error import TelegramError

from .ajustes import Ajustes
from .examen import teclado_resultado, texto_resultado

log = logging.getLogger(__name__)


def esc(texto) -> str:
    return html.escape(str(texto or ""))


def es_imagen_local(imagen_url: str | None) -> bool:
    return bool(imagen_url) and "://" not in imagen_url


def ruta_imagen(ajustes: Ajustes, imagen_url: str | None) -> Path | None:
    if not es_imagen_local(imagen_url):
        return None
    ruta = ajustes.images_dir / imagen_url
    return ruta if ruta.is_file() else None


async def enviar_html(
    bot,
    chat_id: int,
    ajustes: Ajustes,
    texto: str,
    markup,
    imagen_url: str | None,
    etiqueta: str,
):
    """Manda la foto con el texto de pie si hay imagen local; si no, solo texto.

    Devuelve el mensaje enviado, o None si Telegram no acepta nada.
    """
    ruta = ruta_imagen(ajustes, imagen_url)
    try:
        if ruta is not None:
            try:
                return await bot.send_photo(
                    chat_id=chat_id,
                    photo=InputFile(str(ruta)),
                    caption=texto,
                    reply_markup=markup,
                    parse_mode="HTML",
                )
            except TelegramError:
                # Sin foto no se puede publicar la pregunta: se intenta como texto.
                log.warning("Foto no enviada en %s, se intenta texto", etiqueta)
        return await bot.send_message(
            chat_id, texto, reply_markup=markup, parse_mode="HTML"
        )
    except TelegramError as exc:
        log.exception("Error al enviar %s", etiqueta)
        await bot.send_message(
            chat_id, f"⚠️ No se pudo enviar la pregunta ({exc})."
        )
        return None


async def enviar_cierre(bot, chat_id: int, test) -> None:
    """Resultado al cerrar el test, con el botón para repasar."""
    await bot.send_message(
        chat_id,
        texto_resultado(test),
        parse_mode="HTML",
        reply_markup=teclado_resultado(test),
    )


async def editar_markup(query, markup) -> None:
    try:
        await query.edit_message_reply_markup(reply_markup=markup)
    except TelegramError:
        log.debug("No se pudo actualizar el teclado del mensaje", exc_info=True)
