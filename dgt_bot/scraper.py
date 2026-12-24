"""Fase 1: descargador de revista.dgt.es/es/test/ con robots.txt, caché y >=5 s/request.

No descarga imágenes: únicamente guarda su URL. Inspecciona el HTML real
mediante los selectores article.test, section.content_test, h4.tit_not y
span.opcion (verificados sobre capturas de 2024-2025).
"""

import hashlib
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup

from .config import (
    BASE_URL,
    CACHE_DIR,
    DESCARTES_LOG,
   INDICE_URL,
    MIN_INTERVALO_SEG,
    ROBOTS_URL,
    TIMEOUT_SEG,
    USER_AGENT,
)
from .db import conexion, inicializar, insertar_pregunta

MESES = {
    "enero": "01", "febrero": "02", "marzo": "03", "abril": "04",
    "mayo": "05", "junio": "06", "julio": "07", "agosto": "08",
    "septiembre": "09", "octubre": "10", "noviembre": "11", "diciembre": "12",
}
_RE_FECHA = re.compile(r"Fecha\s*:\s*(\d{1,2})/(\d{1,2})/(\d{4})", re.I)
_RE_MES_ANIO = re.compile(r"([A-Za-zÁÉÍÓÚáéíóú]+)\s*(\d{4})")
_RE_NUMERO_INICIO = re.compile(r"^\s*\d+[.)]\s*")
_RE_LETRA_OPCION = re.compile(r"^\s*([aAbBcC])\s*[.):]?")
_RE_CORRECTA = re.compile(r"respuesta\s+correcta\s*:?\s*([aAbBcC])\b", re.I)


class RobotsError(RuntimeError):
    """robots.txt no legible o acceso prohibido: el descargador se detiene."""


class Limitador:
    def __init__(self, min_intervalo: float = MIN_INTERVALO_SEG):
        self.min_intervalo = min_intervalo
        self._ultima: float | None = None

    def esperar(self) -> None:
        ahora = time.monotonic()
        if self._ultima is not None:
            resto = self.min_intervalo - (ahora - self._ultima)
            if resto > 0:
                time.sleep(resto)
        self._ultima = time.monotonic()


class ClienteConCache:
    """Caché local de respuestas 200; toda petición de red pasa por el limitador."""

    def __init__(
        self,
        cache_dir: Path = CACHE_DIR,
        limitador: Limitador | None = None,
        session: requests.Session | None = None,
    ):
        self.cache_dir = cache_dir
        self.limitador = limitador or Limitador()
        self.session = session or requests.Session()
        self.peticiones_red = 0
        self.aciertos_cache = 0
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _ruta(self, url: str) -> Path:
        return self.cache_dir / (hashlib.sha256(url.encode("utf-8")).hexdigest() + ".txt")

    def obtener(self, url: str) -> tuple[int, str, str]:
        """Devuelve (status_code, texto, origen='cache'|'red')."""
        ruta = self._ruta(url)
        if ruta.exists():
            cabecera, _, cuerpo = ruta.read_text(encoding="utf-8").partition("\n\n")
            if cabecera.startswith("200 "):
                self.aciertos_cache += 1
                return 200, cuerpo, "cache"
        self.limitador.esperar()
        self.peticiones_red += 1
        try:
            resp = self.session.get(
                url, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT_SEG
            )
        except requests.RequestException as exc:
            raise RuntimeError(f"Error de red al pedir {url}: {exc}") from exc
        if resp.status_code == 200:
            ruta.write_text(f"200 {resp.url}\n\n{resp.text}", encoding="utf-8")
        return resp.status_code, resp.text, "red"


def verificar_robots(cliente: ClienteConCache, urls: list[str]) -> RobotFileParser:
    """Lee robots.txt antes de cualquier rastreo; si falla o prohíbe, detiene."""
    status, texto, _ = cliente.obtener(ROBOTS_URL)
    if status != 200 or not texto.strip():
        raise RobotsError(
            f"No se pudo leer {ROBOTS_URL} (HTTP {status}); deteniendo el descargador."
        )
    rp = RobotFileParser()
    rp.parse(texto.splitlines())
    for url in [INDICE_URL, *urls]:
        if not rp.can_fetch(USER_AGENT, url):
            raise RobotsError(f"robots.txt prohíbe acceder a {url}; deteniendo.")
    return rp


def fecha_de_pagina(html: str, fallback: str | None = None) -> str | None:
    soup = BeautifulSoup(html, "html.parser")
    tag = soup.select_one("p.fecha_matricula")
    if tag:
        m = _RE_FECHA.search(tag.get_text(" ", strip=True))
        if m:
            dia, mes, anio = m.groups()
            return f"{anio}-{mes.zfill(2)}-{dia.zfill(2)}"
    return fallback


def fecha_de_enlace(texto: str) -> str | None:
    m = _RE_MES_ANIO.search((texto or "").strip())
    if not m:
        return None
    nombre, anio = m.group(1).casefold(), m.group(2)
    mes = MESES.get(nombre)
    return f"{anio}-{mes}" if mes else None


def descubrir_enlaces(html: str, base_url: str = INDICE_URL) -> list[tuple[str, str | None]]:
    """Extrae enlaces a números anteriores del índice, con fecha aproximada si consta."""
    soup = BeautifulSoup(html, "html.parser")
    vistos, enlaces = set(), []
    for a in soup.select("a[href]"):
        href = (a.get("href") or "").strip()
        if "/es/test/" not in href or not re.search(r"\.s?html?$", href, re.I):
            continue
        if "index.shtml" in href.casefold():
            continue
        url = urljoin(base_url, href)
        if url.rstrip("/") == INDICE_URL.rstrip("/") or url in vistos:
            continue
        vistos.add(url)
        texto = a.get("title") or a.get_text(" ", strip=True)
        enlaces.append((url, fecha_de_enlace(texto)))
    return enlaces


def _texto_visible(nodo) -> str:
    return re.sub(r"\s+", " ", nodo.get_text(" ", strip=True)).strip()


def parsear_articulo(article, fuente_url: str, fecha: str | None) -> tuple[dict | None, str | None]:
    """Convierte un article.test en fila de preguntas, o devuelve motivo de descarte."""
    section = article.select_one("section.content_test")
    if section is None:
        return None, "falta section.content_test"

    titulo = section.select_one("h4.tit_not")
    if titulo is None:
        return None, "falta h4.tit_not"
    enunciado = _RE_NUMERO_INICIO.sub("", _texto_visible(titulo))
    if not enunciado:
        return None, "enunciado vacío"

    opciones = {}
    for li in section.select("ul li"):
        span = li.select_one("span.opcion")
        if span is None:
            return None, "opción sin span.opcion"
        m = _RE_LETRA_OPCION.match(_texto_visible(span))
        if not m:
            return None, f"letra de opción no reconocida: {_texto_visible(span)!r}"
        letra = m.group(1).lower()
        if letra in opciones:
            return None, f"opción {letra} repetida"
        texto_op = _texto_visible(li)[len(_texto_visible(span)) :].strip()
        if not texto_op:
            return None, f"texto de opción {letra} vacío"
        opciones[letra] = texto_op
    if set(opciones) != {"a", "b", "c"}:
        return None, f"se esperaban opciones A/B/C, hay {sorted(opciones)}"

    respuesta = section.select_one("div.content_respuesta") or section
    m = _RE_CORRECTA.search(_texto_visible(respuesta))
    if not m:
        return None, "no se encontró 'Respuesta correcta a|b|c'"
    correcta = m.group(1).lower()
    if correcta not in opciones:
        return None, f"respuesta correcta {correcta!r} fuera de A/B/C"

    tag_img = article.select_one("figure img[src]") or article.select_one("img[src]")
    imagen_url = None
    if tag_img is not None:
        imagen_url = urljoin(fuente_url, (tag_img.get("src") or "").strip()) or None
        if imagen_url and not imagen_url.startswith(("http://", "https://")):
            return None, f"URL de imagen inválida: {imagen_url!r}"

    return {
        "enunciado": enunciado,
        "opcion_a": opciones["a"],
        "opcion_b": opciones["b"],
        "opcion_c": opciones["c"],
        "correcta": correcta,
        "imagen_url": imagen_url,
        "fuente_url": fuente_url,
        "fecha_publicacion": fecha,
    }, None


@dataclass
class InformeDescarga:
    paginas_leidas: int = 0
    utiles: int = 0
    duplicadas: int = 0
    descartadas: int = 0
    con_imagen: int = 0
    fechas: list[str] = field(default_factory=list)
    ejemplos: list[dict] = field(default_factory=list)
    peticiones_red: int = 0
    aciertos_cache: int = 0
    descartes_detalle: list[str] = field(default_factory=list)

    def resumen(self) -> str:
        fechas = sorted(f for f in self.fechas if f)
        rango = f"{fechas[0]} .. {fechas[-1]}" if fechas else "sin fechas"
        lineas = [
            "=== Informe Fase 1 (descargador) ===",
            f"Páginas leídas: {self.paginas_leidas} (índice + test)",
            f"Preguntas válidas (nuevas insertadas): {self.utiles}",
            f"Duplicadas: {self.duplicadas}",
            f"Descartadas: {self.descartadas}",
            f"Con imagen (URL guardada, sin descargar): {self.con_imagen}",
            f"Rango de fechas: {rango}",
            f"Peticiones de red: {self.peticiones_red} | respuestas desde caché: {self.aciertos_cache}",
            "",
            "--- 5 ejemplos ---",
        ]
        for i, ej in enumerate(self.ejemplos[:5], 1):
            lineas.append(
                f"{i}. [{ej['fecha_publicacion'] or 'sin fecha'}] {ej['enunciado']}\n"
                f"   A) {ej['opcion_a']}\n   B) {ej['opcion_b']}\n   C) {ej['opcion_c']}\n"
                f"   Correcta: {ej['correcta'].upper()} | Imagen: {ej['imagen_url'] or '—'}\n"
                f"   Fuente: {ej['fuente_url']}"
            )
        return "\n".join(lineas)


def ejecutar_descarga(
    *,
    max_paginas: int | None = None,
    db_path=None,
    cliente: ClienteConCache | None = None,
    limitador: Limitador | None = None,
) -> InformeDescarga:
    inicializar(db_path)
    cliente = cliente or ClienteConCache(limitador=limitador)
    informe = InformeDescarga()

    # 1) robots.txt ANTES de cualquier otra petición; si falla o prohíbe, se detiene
    rp = verificar_robots(cliente, [])
    status_indice, html_indice, _ = cliente.obtener(INDICE_URL)
    if status_indice != 200:
        raise RobotsError(f"No se pudo leer {INDICE_URL} (HTTP {status_indice}).")
    enlaces = descubrir_enlaces(html_indice)
    for url, _ in enlaces:
        if not rp.can_fetch(USER_AGENT, url):
            raise RobotsError(f"robots.txt prohíbe acceder a {url}; deteniendo.")
    informe.paginas_leidas += 1  # índice

    paginas = [INDICE_URL, *[url for url, _ in enlaces]]
    if max_paginas is not None:
        paginas = paginas[: max(1, max_paginas)]

    with conexion(db_path) as conn:
        for url in paginas[1:]:
            fecha_fallback = dict(enlaces).get(url)
            status, html, _ = cliente.obtener(url)
            if status != 200:
                informe.descartes_detalle.append(f"[{url}] HTTP {status}")
                continue
            informe.paginas_leidas += 1
            fecha = fecha_de_pagina(html, fecha_fallback)
            soup = BeautifulSoup(html, "html.parser")
            articulos = soup.select("article.test")
            for n, articulo in enumerate(articulos, 1):
                fila, motivo = parsear_articulo(articulo, url, fecha)
                if fila is None:
                    informe.descartadas += 1
                    informe.descartes_detalle.append(f"[{url} #{n}] {motivo}")
                    continue
                resultado = insertar_pregunta(conn, **fila)
                if resultado == "insertada":
                    informe.utiles += 1
                    if len(informe.ejemplos) < 5:
                        informe.ejemplos.append(fila)
                else:
                    informe.duplicadas += 1
                if fila["imagen_url"]:
                    informe.con_imagen += 1
                informe.fechas.append(fila["fecha_publicacion"] or "")

    informe.peticiones_red = cliente.peticiones_red
    informe.aciertos_cache = cliente.aciertos_cache
    DESCARTES_LOG.parent.mkdir(parents=True, exist_ok=True)
    if informe.descartes_detalle:
        with DESCARTES_LOG.open("a", encoding="utf-8") as fh:
            for linea in informe.descartes_detalle:
                fh.write(linea + "\n")
    return informe
