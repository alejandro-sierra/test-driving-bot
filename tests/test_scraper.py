from pathlib import Path
from urllib.robotparser import RobotFileParser

import pytest

from dgt_bot.config import INDICE_URL, MIN_INTERVALO_SEG, ROBOTS_URL
from dgt_bot.db import conexion, inicializar
from dgt_bot.scraper import (
    ClienteConCache,
    Limitador,
    RobotsError,
    fecha_de_enlace,
    fecha_de_pagina,
    parsear_articulo,
    verificar_robots,
)
from bs4 import BeautifulSoup

FIXTURE = Path("tests/fixtures/test_sample.html").read_text(encoding="utf-8")


class ClienteFalso:
    def __init__(self, respuestas: dict[str, tuple[int, str]]):
        self.respuestas = respuestas
        self.peticiones_red = 0
        self.aciertos_cache = 0

    def obtener(self, url):
        self.peticiones_red += 1
        return self.respuestas.get(url, (503, "<HTML><TITLE>Error</TITLE></HTML>"))[0], self.respuestas.get(url, (503, ""))[1], "red"


def test_fecha_y_enlace():
    assert fecha_de_pagina(FIXTURE) == "2025-07-18"
    assert fecha_de_enlace("Octubre 2022") == "2022-10"
    assert fecha_de_enlace("Marzo2022") == "2022-03"
    assert fecha_de_enlace("Sin fecha") is None


def test_parser_extrae_selectores_y_descarta_incompletas():
    soup = BeautifulSoup(FIXTURE, "html.parser")
    resultados = [parsear_articulo(a, INDICE_URL, "2025-07-18") for a in soup.select("article.test")]
    assert len(resultados) == 3
    p1, m1 = resultados[0]
    assert m1 is None
    assert p1["correcta"] == "c"
    assert p1["enunciado"].startswith("Debido a una emergencia")
    assert p1["imagen_url"] == "https://revista.dgt.es/Galerias/test/N-253/Test-253-P01-250x226.jpg"
    assert p1["fuente_url"] == INDICE_URL
    assert p1["fecha_publicacion"] == "2025-07-18"

    p2, m2 = resultados[1]
    assert m2 is None and p2["correcta"] == "a"  # mayúscula + "CON MÁS DETALLE"
    assert p2["imagen_url"] is None

    p3, m3 = resultados[2]
    assert p3 is None and "Respuesta correcta" in m3


def test_robots_no_legible_detiene():
    with pytest.raises(RobotsError, match="No se pudo leer"):
        verificar_robots(ClienteFalso({ROBOTS_URL: (503, "<error/>")}), [])


def test_robots_prohibe_detiene():
    cliente = ClienteFalso({ROBOTS_URL: (200, "User-agent: *\nDisallow: /es/test/\n")})
    with pytest.raises(RobotsError, match="prohíbe"):
        verificar_robots(cliente, [])


def test_robots_permite():
    cliente = ClienteFalso({ROBOTS_URL: (200, "User-agent: *\nAllow: /\n")})
    rp = verificar_robots(cliente, [])
    assert isinstance(rp, RobotFileParser)


def test_limitador_respeta_intervalo(monkeypatch):
    esperas = []
    monkeypatch.setattr("dgt_bot.scraper.time.sleep", lambda s: esperas.append(s))
    monkeypatch.setattr("dgt_bot.scraper.time.monotonic", lambda: 100.0)
    lim = Limitador(MIN_INTERVALO_SEG)
    lim.esperar()
    monkeypatch.setattr("dgt_bot.scraper.time.monotonic", lambda: 102.0)
    lim.esperar()
    assert esperas == [3.0]


def test_cache_evita_peticion_red(tmp_path, monkeypatch):
    monkeypatch.setattr("dgt_bot.scraper.time.sleep", lambda s: None)
    url = "https://example.com/pagina"
    cliente = ClienteConCache(tmp_path)
    resp = type("R", (), {"status_code": 200, "url": url, "text": "<html>ok</html>"})()
    monkeypatch.setattr(cliente.session, "get", lambda *a, **k: resp)
    assert cliente.obtener(url) == (200, "<html>ok</html>", "red")
    assert cliente.obtener(url) == (200, "<html>ok</html>", "cache")
    assert cliente.peticiones_red == 1
    assert cliente.aciertos_cache == 1
