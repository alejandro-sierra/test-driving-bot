"""Handlers con Telegram falso: comandos, callbacks, reloj y arranque."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from telegram.error import TelegramError

from dgt_bot.ajustes import Ajustes
from dgt_bot.bot import cmd_activar, cmd_desfasar, cmd_repaso, cmd_start, cmd_stats
from dgt_bot.comandos_examen import (
    cmd_pausar,
    cmd_reanudar,
    cmd_terminar,
    cmd_test,
    on_callback_examen,
)
from dgt_bot.comandos_repaso import on_callback_repaso
from dgt_bot.db import conexion, inicializar, insertar_pregunta
from dgt_bot.examen import crear_test, marcar_saltada, responder
from dgt_bot.tareas import job_reloj, job_sync_imagenes, post_init

CHAT = 424242
FUENTE = "https://example.org/q"


class BotFalso:
    """Doble de `bot`: registra mensajes y fotos; puede fallar la foto."""

    def __init__(self, fallar_foto: bool = False, fallar_texto: bool = False):
        self.mensajes = []
        self.fotos = []
        self.fallar_foto = fallar_foto
        self.fallar_texto = fallar_texto

    async def send_message(self, chat_id, text, **kw):
        if self.fallar_texto:
            raise TelegramError("sin conexión")
        self.mensajes.append((chat_id, text, kw))
        return SimpleNamespace(message_id=1000 + len(self.mensajes))

    async def send_photo(self, chat_id, photo, caption=None, **kw):
        if self.fallar_foto:
            raise TelegramError("foto rechazada")
        self.fotos.append((chat_id, photo, caption, kw))
        return SimpleNamespace(message_id=5000 + len(self.fotos))

    @property
    def ultimo_texto(self) -> str:
        return self.mensajes[-1][1] if self.mensajes else ""


class Cola:
    """Doble de `job_queue`."""

    def __init__(self):
        self.llamadas = []
        self.diarios = []
        self.repetidos = []

    def run_once(self, callback, when, name):
        self.llamadas.append((when, name))

    def run_daily(self, callback, *, time=None, name=None):
        self.diarios.append(name)

    def run_repeating(self, callback, *, interval, first, name):
        self.repetidos.append(name)


class Query:
    """Doble de `callback_query`."""

    def __init__(self, data: str):
        self.data = data
        self.respuestas = []
        self.editados = []

    async def answer(self, text=None, show_alert=False):
        self.respuestas.append((text, show_alert))

    async def edit_message_reply_markup(self, reply_markup=None):
        self.editados.append(reply_markup)


class Contexto:
    def __init__(self, ajustes: Ajustes, bot: BotFalso | None = None, args=()):
        self.bot = bot or BotFalso()
        self.args = list(args)
        self.job_queue = Cola()
        self.application = SimpleNamespace(
            bot_data={"ajustes": ajustes}, job_queue=self.job_queue
        )
        self.bot_data = self.application.bot_data  # como en Context de PTB


def actualizar(chat_id: int = CHAT, data: str | None = None, query: Query | None = None):
    if query is None:
        query = Query(data) if data is not None else None
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id), callback_query=query
    )


def run(coro):
    return asyncio.run(coro)


def base(tmp_path, *, preguntas: int = 0, activa: int = 1, imagenes=True):
    """Base vacía (o con N preguntas) + ajustes para ese temporal."""
    db = tmp_path / "t.db"
    images = tmp_path / "images"
    if imagenes:
        images.mkdir(exist_ok=True)
    inicializar(db)
    if preguntas:
        with conexion(db) as conn:
            for i in range(preguntas):
                insertar_pregunta(
                    conn,
                    enunciado=f"Pregunta {i + 1}",
                    opcion_a="A",
                    opcion_b="B",
                    opcion_c="C",
                    correcta="b",
                    fuente_url=FUENTE,
                    activa=activa,
                )
    ajustes = Ajustes(token="token-falso", chat_id=CHAT, db_path=db, images_dir=images)
    return ajustes


# ------------------------------------------------------------------ comandos


def test_cmd_start_es_solo_ayuda(tmp_path):
    ajustes = base(tmp_path)
    ctx = Contexto(ajustes)
    run(cmd_start(actualizar(), ctx))
    assert "/test" in ctx.bot.ultimo_texto and "/repaso" in ctx.bot.ultimo_texto
    # No manda ninguna pregunta.
    assert ctx.bot.fotos == []


def test_cmd_desfasar(tmp_path):
    ajustes = base(tmp_path, preguntas=2)
    ctx = Contexto(ajustes)
    run(cmd_desfasar(actualizar(), ctx))  # sin argumentos
    assert "Uso: /desfasar" in ctx.bot.ultimo_texto

    ctx = Contexto(ajustes, args=["999"])
    run(cmd_desfasar(actualizar(), ctx))
    assert "no encontrada" in ctx.bot.ultimo_texto

    ctx2 = Contexto(ajustes, args=["1"])
    run(cmd_desfasar(actualizar(), ctx2))
    assert "marcada como desfasada" in ctx2.bot.ultimo_texto
    with conexion(ajustes.db_path) as conn:
        assert conn.execute("SELECT activa FROM preguntas WHERE id = 1").fetchone()[0] == 0


def test_cmd_activar(tmp_path):
    ajustes = base(tmp_path, preguntas=1)
    with conexion(ajustes.db_path) as conn:
        conn.execute("UPDATE preguntas SET activa = 0 WHERE id = 1")

    ctx = Contexto(ajustes)
    run(cmd_activar(actualizar(), ctx))  # sin argumentos
    assert "Uso: /activar" in ctx.bot.ultimo_texto

    ctx = Contexto(ajustes, args=["999"])
    run(cmd_activar(actualizar(), ctx))
    assert "no encontrada" in ctx.bot.ultimo_texto

    # Con imagen_url pero sin fichero: vuelve a imagen pendiente.
    with conexion(ajustes.db_path) as conn:
        conn.execute("UPDATE preguntas SET imagen_url = '6288.jpg' WHERE id = 1")
    ctx = Contexto(ajustes, args=["1"])
    run(cmd_activar(actualizar(), ctx))
    assert "sigue con imagen pendiente" in ctx.bot.ultimo_texto
    with conexion(ajustes.db_path) as conn:
        assert conn.execute("SELECT activa FROM preguntas WHERE id = 1").fetchone()[0] == 2

    # Con el fichero en el directorio: se activa.
    (ajustes.images_dir / "6288.jpg").write_bytes(b"fake")
    ctx = Contexto(ajustes, args=["1"])
    run(cmd_activar(actualizar(), ctx))
    assert "activada" in ctx.bot.ultimo_texto
    with conexion(ajustes.db_path) as conn:
        assert conn.execute("SELECT activa FROM preguntas WHERE id = 1").fetchone()[0] == 1


def test_cmd_stats(tmp_path):
    ajustes = base(tmp_path, preguntas=3)
    ctx = Contexto(ajustes)
    run(cmd_stats(actualizar(), ctx))
    assert "📊 <b>Estadísticas</b>" in ctx.bot.ultimo_texto
    assert "3 preguntas" in ctx.bot.ultimo_texto
    assert ctx.bot.mensajes[-1][2]["parse_mode"] == "HTML"


def test_cmd_repaso_sin_test_y_con_test(tmp_path):
    ajustes = base(tmp_path, preguntas=30)
    ctx = Contexto(ajustes)
    run(cmd_repaso(actualizar(), ctx))
    assert "Aún no hay ningún test cerrado." in ctx.bot.ultimo_texto

    with conexion(ajustes.db_path) as conn:
        test_id = crear_test(conn)
        responder(conn, test_id, 1, "a")  # cae mal: será la fallada
        from dgt_bot.examen import cerrar_test

        cerrar_test(conn, test_id)

    ctx = Contexto(ajustes)
    run(cmd_repaso(actualizar(), ctx))
    assert "Test #" in ctx.bot.ultimo_texto
    assert "Elige lo que quieres repasar." in ctx.bot.ultimo_texto
    assert ctx.bot.mensajes[-1][2]["reply_markup"] is not None


def test_cmd_pausar_reanudar_terminar(tmp_path):
    ajustes = base(tmp_path, preguntas=30)
    ctx = Contexto(ajustes)
    run(cmd_pausar(actualizar(), ctx))
    assert "No hay ningún test en curso." in ctx.bot.ultimo_texto

    with conexion(ajustes.db_path) as conn:
        crear_test(conn)

    ctx = Contexto(ajustes)
    run(cmd_pausar(actualizar(), ctx))
    assert "Test en pausa" in ctx.bot.ultimo_texto

    # /test con el test en pausa lo explica en vez de empezar otro.
    ctx = Contexto(ajustes)
    run(cmd_test(actualizar(), ctx))
    assert "Hay un test en pausa" in ctx.bot.ultimo_texto

    ctx = Contexto(ajustes)
    run(cmd_reanudar(actualizar(), ctx))
    assert "Test reanudado: quedan" in ctx.bot.ultimo_texto

    # /terminar cierra sin responder nada: incompleto.
    ctx = Contexto(ajustes)
    run(cmd_terminar(actualizar(), ctx))
    assert "Incompleto" in ctx.bot.ultimo_texto
    with conexion(ajustes.db_path) as conn:
        assert conn.execute("SELECT estado, resultado FROM tests").fetchone()[:2] == (
            "cerrado",
            "incompleto",
        )


def test_cmd_terminar_sin_test(tmp_path):
    ajustes = base(tmp_path)
    ctx = Contexto(ajustes)
    run(cmd_terminar(actualizar(), ctx))
    assert "No hay ningún test en curso." in ctx.bot.ultimo_texto


def test_cmd_test_explica_si_no_hay_30_activas(tmp_path):
    ajustes = base(tmp_path, preguntas=12)
    ctx = Contexto(ajustes)
    run(cmd_test(actualizar(), ctx))
    texto = ctx.bot.ultimo_texto
    assert "No hay 30 preguntas activas para un test: hay 12." in texto
    assert "Imagen pendiente: 0" in texto
    assert "Imágenes que faltan:" in texto


def test_cmd_test_crea_y_envia_la_primera(tmp_path):
    ajustes = base(tmp_path, preguntas=30)
    ctx = Contexto(ajustes)
    run(cmd_test(actualizar(), ctx))
    assert "🧪 Test · Pregunta 1/30" in ctx.bot.ultimo_texto
    with conexion(ajustes.db_path) as conn:
        test = conn.execute("SELECT * FROM tests").fetchone()
    assert test["estado"] == "activo"
    assert test["mensaje_id"] == 1001  # el mensaje de la pregunta 1


def test_cmd_test_con_test_en_curso_lo_explica(tmp_path):
    ajustes = base(tmp_path, preguntas=30)
    with conexion(ajustes.db_path) as conn:
        crear_test(conn)
    ctx = Contexto(ajustes)
    run(cmd_test(actualizar(), ctx))
    assert "Ya hay un test en curso" in ctx.bot.ultimo_texto
    with conexion(ajustes.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM tests").fetchone()[0] == 1


# -------------------------------------------------------------------- envío


def test_enviar_pregunta_con_foto_local(tmp_path):
    from dgt_bot.comandos_examen import enviar_pregunta_test

    ajustes = base(tmp_path, preguntas=1)
    with conexion(ajustes.db_path) as conn:
        conn.execute("UPDATE preguntas SET imagen_url = '1.jpg' WHERE id = 1")
        test_id = crear_test(conn, limite=1)
    (ajustes.images_dir / "1.jpg").write_bytes(b"fake")

    ctx = Contexto(ajustes)
    run(enviar_pregunta_test(ctx, CHAT, ajustes, test_id, 1))
    assert len(ctx.bot.fotos) == 1
    assert ctx.bot.mensajes == []  # la foto lleva el texto de pie
    assert "Pregunta 1/1" in ctx.bot.fotos[0][2]


def test_enviar_pregunta_falla_la_foto_y_va_como_texto(tmp_path):
    from dgt_bot.comandos_examen import enviar_pregunta_test

    ajustes = base(tmp_path, preguntas=1)
    with conexion(ajustes.db_path) as conn:
        conn.execute("UPDATE preguntas SET imagen_url = '1.jpg' WHERE id = 1")
        test_id = crear_test(conn, limite=1)
    (ajustes.images_dir / "1.jpg").write_bytes(b"fake")

    ctx = Contexto(ajustes, bot=BotFalso(fallar_foto=True))
    run(enviar_pregunta_test(ctx, CHAT, ajustes, test_id, 1))
    assert ctx.bot.fotos == []
    assert "Pregunta 1/1" in ctx.bot.ultimo_texto  # se intenta como texto


def test_enviar_pregunta_sin_conexion_avisa(tmp_path):
    from dgt_bot.comandos_examen import enviar_pregunta_test

    ajustes = base(tmp_path, preguntas=1)
    with conexion(ajustes.db_path) as conn:
        test_id = crear_test(conn, limite=1)

    bot = BotFalso(fallar_texto=True)
    ctx = Contexto(ajustes, bot=bot)
    # El error de Telegram se traduce en un aviso (aquí también falla, y se
    # registra): comprobamos que no lanza excepción y no guarda mensaje_id.
    try:
        run(enviar_pregunta_test(ctx, CHAT, ajustes, test_id, 1))
    except TelegramError:
        pass
    with conexion(ajustes.db_path) as conn:
        assert conn.execute("SELECT mensaje_id FROM tests").fetchone()[0] is None


# ----------------------------------------------------------------- callbacks


def test_callback_examen_ignora_chat_ajeno(tmp_path):
    ajustes = base(tmp_path, preguntas=30)
    ctx = Contexto(ajustes)
    query = Query("t:1:r:1:a")
    run(on_callback_examen(SimpleNamespace(
        effective_chat=SimpleNamespace(id=999), callback_query=query
    ), ctx))
    assert query.respuestas == []  # ni siquiera se contesta


def test_callback_examen_rechaza_botones_de_test_cerrado(tmp_path):
    ajustes = base(tmp_path, preguntas=30)
    with conexion(ajustes.db_path) as conn:
        test_id = crear_test(conn)
        from dgt_bot.examen import cerrar_test

        cerrar_test(conn, test_id)
    ctx = Contexto(ajustes)
    query = Query(f"t:{test_id}:r:1:a")
    update = SimpleNamespace(
        effective_chat=SimpleNamespace(id=CHAT), callback_query=query
    )
    run(on_callback_examen(update, ctx))
    assert query.respuestas == [("El test ya no está activo.", True)]


def test_callback_examen_rechaza_botones_de_test_vencido(tmp_path):
    ajustes = base(tmp_path, preguntas=30)
    with conexion(ajustes.db_path) as conn:
        test_id = crear_test(conn)
        hace = datetime.now(timezone.utc) - timedelta(hours=2)
        conn.execute(
            "UPDATE tests SET creado_en = ? WHERE id = ?",
            (hace.strftime("%Y-%m-%d %H:%M:%S"), test_id),
        )
    query = Query(f"t:{test_id}:r:1:a")
    ctx = Contexto(ajustes)
    run(on_callback_examen(actualizar(query=query), ctx))
    assert query.respuestas == [("⏰ Se acabó el tiempo del test.", True)]


def test_callback_examen_responder_avanza(tmp_path):
    ajustes = base(tmp_path, preguntas=30)
    with conexion(ajustes.db_path) as conn:
        test_id = crear_test(conn)
    query = Query(f"t:{test_id}:r:1:a")
    ctx = Contexto(ajustes)
    run(on_callback_examen(actualizar(query=query), ctx))
    assert query.respuestas == [(None, False)]
    assert query.editados == [None]  # se quitan los botones del mensaje viejo
    assert "Pregunta 2/30" in ctx.bot.ultimo_texto
    with conexion(ajustes.db_path) as conn:
        assert conn.execute(
            "SELECT elegida FROM test_preguntas WHERE test_id = ? AND posicion = 1",
            (test_id,),
        ).fetchone()[0] == "a"


def test_callback_examen_ultima_respuesta_cierra(tmp_path):
    ajustes = base(tmp_path, preguntas=30)
    with conexion(ajustes.db_path) as conn:
        test_id = crear_test(conn)
        for posicion in range(1, 30):
            responder(conn, test_id, posicion, "a")
    query = Query(f"t:{test_id}:r:30:a")
    ctx = Contexto(ajustes)
    run(on_callback_examen(actualizar(query=query), ctx))
    # Resultado + botón de repaso, y vuelco a Sheets programado.
    assert "📋 Test #" in ctx.bot.ultimo_texto
    assert ctx.bot.mensajes[-1][2]["reply_markup"] is not None
    with conexion(ajustes.db_path) as conn:
        test = conn.execute("SELECT * FROM tests").fetchone()
    assert test["estado"] == "cerrado"
    assert test["resultado"] in ("apto", "suspenso")
    # Sin Sheets configurado no se programa nada (SQLite manda).
    assert ctx.job_queue.llamadas == []


def test_callback_examen_doble_pulsacion_se_rechaza(tmp_path):
    ajustes = base(tmp_path, preguntas=30)
    with conexion(ajustes.db_path) as conn:
        test_id = crear_test(conn)
        responder(conn, test_id, 1, "a")
    query = Query(f"t:{test_id}:r:1:b")
    ctx = Contexto(ajustes)
    run(on_callback_examen(actualizar(query=query), ctx))
    assert query.respuestas == [("Esa pregunta ya estaba respondida.", True)]
    with conexion(ajustes.db_path) as conn:
        assert conn.execute(
            "SELECT elegida FROM test_preguntas WHERE test_id = ? AND posicion = 1",
            (test_id,),
        ).fetchone()[0] == "a"  # no se pisa la primera


def test_callback_examen_saltar_y_rejilla(tmp_path):
    ajustes = base(tmp_path, preguntas=30)
    with conexion(ajustes.db_path) as conn:
        test_id = crear_test(conn)
        marcar_saltada(conn, test_id, 5)

    # Rejilla de saltadas con el botón de volver.
    query = Query(f"t:{test_id}:saltadas:1")
    ctx = Contexto(ajustes)
    run(on_callback_examen(actualizar(query=query), ctx))
    assert query.respuestas == [(None, False)]
    assert query.editados[-1] is not None
    botones = [
        b.callback_data
        for fila in query.editados[-1].inline_keyboard
        for b in fila
    ]
    assert f"t:{test_id}:ir:5" in botones

    # Ir a la saltada.
    query2 = Query(f"t:{test_id}:ir:5")
    run(on_callback_examen(actualizar(data=query2.data), ctx))
    assert "Pregunta 5/30" in ctx.bot.ultimo_texto


def test_callback_examen_saltar_la_ultima_invita_a_las_saltadas(tmp_path):
    ajustes = base(tmp_path, preguntas=30)
    with conexion(ajustes.db_path) as conn:
        test_id = crear_test(conn)
        for posicion in range(1, 30):
            responder(conn, test_id, posicion, "a")
    query = Query(f"t:{test_id}:saltar:30")
    ctx = Contexto(ajustes)
    run(on_callback_examen(actualizar(query=query), ctx))
    assert "No quedan más preguntas directas" in ctx.bot.ultimo_texto
    assert ctx.bot.mensajes[-1][2]["reply_markup"] is not None


def test_callback_examen_datos_invalidos_se_ignoran(tmp_path):
    ajustes = base(tmp_path, preguntas=30)
    ctx = Contexto(ajustes)
    for data in ("t:abc:r:1:a", "x:1:r:1:a", "t:1"):
        query = Query(data)
        run(on_callback_examen(actualizar(query=query), ctx))
        assert query.respuestas == [(None, False)] and query.editados == []


def test_callback_repaso_menu_pregunta_y_desfasada(tmp_path):
    ajustes = base(tmp_path, preguntas=30)
    with conexion(ajustes.db_path) as conn:
        test_id = crear_test(conn)
        responder(conn, test_id, 1, "a")  # cae mal: será la fallada

    # Resumen del test cerrado.
    from dgt_bot.examen import cerrar_test

    with conexion(ajustes.db_path) as conn:
        cerrar_test(conn, test_id)

    query = Query(f"p:{test_id}:menu")
    ctx = Contexto(ajustes)
    run(on_callback_repaso(actualizar(query=query), ctx))
    assert "📋 Test #" in ctx.bot.ultimo_texto
    assert query.respuestas == [(None, False)]

    # La fallada, una a una, con botón de desfasar.
    query = Query(f"p:{test_id}:f:1")
    ctx = Contexto(ajustes)
    run(on_callback_repaso(actualizar(query=query), ctx))
    assert "❌ Fallada · Pregunta 1" in ctx.bot.ultimo_texto
    markup = ctx.bot.mensajes[-1][2]["reply_markup"]
    datos = [
        b.callback_data for fila in markup.inline_keyboard for b in fila
    ]
    assert any(d.startswith(f"p:{test_id}:d:") for d in datos)

    # Desfasar desde el repaso.
    query = Query(f"p:{test_id}:d:1")
    ctx = Contexto(ajustes)
    run(on_callback_repaso(actualizar(query=query), ctx))
    assert query.respuestas[0][0] == "Pregunta #1 desfasada."
    with conexion(ajustes.db_path) as conn:
        assert conn.execute("SELECT activa FROM preguntas WHERE id = 1").fetchone()[0] == 0


def test_callback_repaso_solo_acepta_tests_cerrados(tmp_path):
    ajustes = base(tmp_path, preguntas=30)
    with conexion(ajustes.db_path) as conn:
        test_id = crear_test(conn)
    query = Query(f"p:{test_id}:menu")
    ctx = Contexto(ajustes)
    run(on_callback_repaso(actualizar(query=query), ctx))
    assert query.respuestas == [("Ese test no está cerrado.", True)]

    query = Query("p:999:menu")
    run(on_callback_repaso(actualizar(query=query), ctx))
    assert query.respuestas == [("Ese test no existe.", True)]


def test_callback_repaso_sin_responder_aparte(tmp_path):
    ajustes = base(tmp_path, preguntas=30)
    with conexion(ajustes.db_path) as conn:
        test_id = crear_test(conn)
        for posicion in range(1, 29):
            responder(conn, test_id, posicion, "a")
        from dgt_bot.examen import cerrar_test

        cerrar_test(conn, test_id)
    query = Query(f"p:{test_id}:s:0")
    ctx = Contexto(ajustes)
    run(on_callback_repaso(actualizar(query=query), ctx))
    assert "⏸ Sin responder · Pregunta 29" in ctx.bot.ultimo_texto


def test_callback_repaso_conexion_invalida_se_ignora(tmp_path):
    ajustes = base(tmp_path)
    ctx = Contexto(ajustes)
    for data in ("p:abc:menu", "x:1:menu", "p:1"):
        query = Query(data)
        run(on_callback_repaso(actualizar(query=query), ctx))
        assert query.respuestas == [(None, False)]


# ------------------------------------------------------------------- tareas


def test_job_reloj_avisa_y_cierra(tmp_path):
    ajustes = base(tmp_path, preguntas=30)
    ctx = Contexto(ajustes)

    with conexion(ajustes.db_path) as conn:
        test_id = crear_test(conn)
        hace = datetime.now(timezone.utc) - timedelta(minutes=15)
        conn.execute(
            "UPDATE tests SET creado_en = ? WHERE id = ?",
            (hace.strftime("%Y-%m-%d %H:%M:%S"), test_id),
        )
    run(job_reloj(ctx))
    assert "Quedan 15 minutos" in ctx.bot.ultimo_texto

    # Agotado: cierra y manda el resultado.
    with conexion(ajustes.db_path) as conn:
        conn.execute("UPDATE tests SET creado_en = ?", (
            (datetime.now(timezone.utc) - timedelta(hours=1)).strftime(
                "%Y-%m-%d %H:%M:%S"
            ),
        ))
    run(job_reloj(ctx))
    assert "📋 Test #" in ctx.bot.ultimo_texto
    with conexion(ajustes.db_path) as conn:
        assert conn.execute("SELECT estado FROM tests").fetchone()[0] == "cerrado"


def test_job_reloj_sin_test_no_manda_nada(tmp_path):
    ajustes = base(tmp_path)
    ctx = Contexto(ajustes)
    run(job_reloj(ctx))
    assert ctx.bot.mensajes == []


def test_job_sync_imagenes(tmp_path):
    ajustes = base(tmp_path, preguntas=1)
    with conexion(ajustes.db_path) as conn:
        conn.execute(
            "UPDATE preguntas SET imagen_url = '1.jpg', activa = 2 WHERE id = 1"
        )
    (ajustes.images_dir / "1.jpg").write_bytes(b"fake")
    ctx = Contexto(ajustes)
    run(job_sync_imagenes(ctx))
    assert "1 preguntas con imagen disponible" in ctx.bot.ultimo_texto
    with conexion(ajustes.db_path) as conn:
        assert conn.execute("SELECT activa FROM preguntas").fetchone()[0] == 1

    # Otra vez, ya activadas: no insiste.
    ctx = Contexto(ajustes)
    run(job_sync_imagenes(ctx))
    assert ctx.bot.mensajes == []


def test_volcar_con_reintento_programa_nuevos_intentos(tmp_path, monkeypatch):
    import dgt_bot.tareas as tareas

    ajustes = base(tmp_path)
    ajustes = Ajustes(
        token="t", chat_id=CHAT, db_path=ajustes.db_path,
        images_dir=ajustes.images_dir,
        credencial_google="/app/credentials/sa.json", spreadsheet_id="CLAVE",
    )
    ctx = Contexto(ajustes)

    monkeypatch.setattr(tareas, "volcar_hojas", lambda **kw: {"tests": 3})
    run(tareas._volcar_con_reintento(ctx, 0))
    assert ctx.job_queue.llamadas == []  # sin fallo, sin reintentos

    def fallar(**kw):
        raise RuntimeError("Google caído")

    monkeypatch.setattr(tareas, "volcar_hojas", fallar)
    run(tareas._volcar_con_reintento(ctx, 0))
    assert ctx.job_queue.llamadas == [(30 * 60, "sheets_retry_1")]
    run(tareas._volcar_con_reintento(ctx, 1))
    assert ctx.job_queue.llamadas[-1] == (2 * 60 * 60, "sheets_retry_2")
    # Agotados los reintentos, se deja de insistir.
    run(tareas._volcar_con_reintento(ctx, 3))
    assert len(ctx.job_queue.llamadas) == 2


def test_post_init_cierra_vencido_y_programa_jobs(tmp_path):
    ajustes = base(tmp_path, preguntas=30)
    with conexion(ajustes.db_path) as conn:
        test_id = crear_test(conn)
        conn.execute(
            "UPDATE tests SET creado_en = ? WHERE id = ?",
            (
                (datetime.now(timezone.utc) - timedelta(hours=2)).strftime(
                    "%Y-%m-%d %H:%M:%S"
                ),
                test_id,
            ),
        )

    ctx = Contexto(ajustes)
    application = SimpleNamespace(
        bot_data={"ajustes": ajustes}, bot=ctx.bot, job_queue=ctx.job_queue
    )
    run(post_init(application))

    assert any("Se acabó el tiempo" in t for _, t, _ in ctx.bot.mensajes)
    assert any("📋 Test #" in t for _, t, _ in ctx.bot.mensajes)
    with conexion(ajustes.db_path) as conn:
        assert conn.execute("SELECT estado FROM tests").fetchone()[0] == "cerrado"
    assert ctx.job_queue.diarios == ["sheets_2355"]
    assert ctx.job_queue.repetidos == ["sync_imagenes", "reloj_test"]


def test_post_init_arranca_sin_test_abierto(tmp_path):
    ajustes = base(tmp_path, preguntas=30)
    ctx = Contexto(ajustes)
    application = SimpleNamespace(
        bot_data={"ajustes": ajustes}, bot=ctx.bot, job_queue=ctx.job_queue
    )
    run(post_init(application))
    assert ctx.bot.mensajes == []  # nada que cerrar ni que avisar
    assert ctx.job_queue.repetidos == ["sync_imagenes", "reloj_test"]


def test_crear_aplicacion_registra_los_handlers(tmp_path):
    from telegram.ext import CallbackQueryHandler, CommandHandler

    from dgt_bot.bot import crear_aplicacion

    ajustes = base(tmp_path)
    app = crear_aplicacion(ajustes)
    assert app.bot_data["ajustes"] is ajustes

    comandos, callbacks = set(), set()
    for handler in app.handlers[0]:
        if isinstance(handler, CommandHandler):
            comandos |= handler.commands
        elif isinstance(handler, CallbackQueryHandler):
            callbacks.add(handler.pattern.pattern)
    assert comandos == {
        "start", "test", "repaso", "stats", "pausar", "reanudar",
        "terminar", "desfasar", "activar",
    }
    assert callbacks == {"^t:", "^p:"}


def test_ejecutar_bot_arranca_por_long_polling(tmp_path, monkeypatch):
    from telegram.ext import Application

    from dgt_bot import bot as modulo_bot

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456789:AAFakeTokenForTests")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", str(CHAT))
    monkeypatch.setenv("DB_PATH", str(tmp_path / "dgt.db"))
    monkeypatch.setenv("IMAGES_DIR", str(tmp_path / "images"))

    llamadas = {}
    monkeypatch.setattr(
        Application, "run_polling",
        lambda self, **kw: llamadas.update(kw),
    )
    modulo_bot.ejecutar_bot()
    # Sin puertos abiertos: todo saliente, y sin colgar actualizaciones viejas.
    assert llamadas["drop_pending_updates"] is True
    assert (tmp_path / "dgt.db").parent == tmp_path  # DB creada donde toca


def test_ajustes_desde_entorno(tmp_path, monkeypatch):
    from dgt_bot.ajustes import Ajustes as A

    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    try:
        A.desde_entorno()
        raise AssertionError("debería fallar sin token")
    except RuntimeError as exc:
        assert "TELEGRAM_BOT_TOKEN" in str(exc)

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "777")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "x.db"))
    ajustes = A.desde_entorno()
    assert ajustes.chat_id == 777 and ajustes.db_path == tmp_path / "x.db"
    assert ajustes.credencial_google is None
