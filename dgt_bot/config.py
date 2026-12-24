import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = Path(
    os.getenv("DB_PATH", str(Path(os.getenv("DATA_DIR", str(ROOT / "data"))) / "dgt.db"))
)
DATA_DIR = Path(os.getenv("DATA_DIR", str(DB_PATH.parent)))
CACHE_DIR = DATA_DIR / "cache"
IMAGES_DIR = Path(os.getenv("IMAGES_DIR", str(DATA_DIR / "images")))
DESCARTES_LOG = DATA_DIR / "descartes.log"
SCHEMA_PATH = ROOT / "schema.sql"

SEED_B_PATH = ROOT / "semilla" / "data_B.json"
SEED_B_URL = (
    "https://raw.githubusercontent.com/donmerendolo/anki-carnet-conducir/"
    "master/data/data_B.json"
)
SEED_RACHABO_URL = (
    "https://raw.githubusercontent.com/rachabo/dgt_tests/master/scraperMysql.php"
)

BASE_URL = "https://revista.dgt.es"
INDICE_URL = f"{BASE_URL}/es/test/"
ROBOTS_URL = f"{BASE_URL}/robots.txt"

# User-Agent fijo: no se modifica ni se alterna para esquivar respuestas del servidor.
USER_AGENT = "TestDrivingBot/1.0"
MIN_INTERVALO_SEG = 5.0
TIMEOUT_SEG = 30

# Semilla opcional de rachabo/dgt_tests: marcada como antigua 2013-2018.
FECHA_SEMILLA_ANTIGUA = "2013-2018"
FUENTE_SEMILLA_ANTIGUA = SEED_RACHABO_URL

# Valores de preguntas.activa:
ACTIVA = 1          # lista para preguntar
DESFASADA = 0       # marcada como desfasada desde el bot o por CLI
IMAGEN_PENDIENTE = 2  # tiene imagen_url pero falta el fichero en IMAGES_DIR
