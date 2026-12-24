from dgt_bot.hashing import calcular_hash

OPCIONES = {"a": "40 km/h", "b": "60 km/h", "c": "80 km/h"}
IMG = "http://revista.dgt.es/Galerias/test/N-244/Test244-P1.jpg"


def test_hash_ignora_espacios_y_mayusculas():
    h1 = calcular_hash("  En las autovías, ¿cuál es?  ", OPCIONES, IMG)
    h2 = calcular_hash("en las autovías, ¿cuál es?", {k: v.upper() for k, v in OPCIONES.items()}, IMG)
    assert h1 == h2


def test_hash_incluye_url_imagen():
    sin_img = calcular_hash("Pregunta", OPCIONES, None)
    con_img = calcular_hash("Pregunta", OPCIONES, IMG)
    otra_img = calcular_hash("Pregunta", OPCIONES, IMG.replace("P1", "P2"))
    assert len({sin_img, con_img, otra_img}) == 3
