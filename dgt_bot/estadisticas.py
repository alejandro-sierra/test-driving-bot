"""Texto de /stats: totales, progreso de hoy, últimos tests y más falladas."""

import html
import sqlite3

from .seleccion import OBJETIVO_DIARIO

LIMITE_TESTS = 5
LIMITE_FALLADAS = 5
ANCHO_ENUNCIADO = 60


def _esc(texto) -> str:
    return html.escape(str(texto or ""))


def _cortar(texto: str, ancho: int = ANCHO_ENUNCIADO) -> str:
    texto = " ".join(str(texto or "").split())
    return texto if len(texto) <= ancho else texto[: ancho - 1] + "…"


def _minutos(segundos) -> str:
    minutos, resto = divmod(int(segundos or 0), 60)
    return f"{minutos} min {resto} s"


def _plural(n: int, palabra: str) -> str:
    """'1 activa' / '3 activas': recuento con el singular bien puesto."""
    return f"{n} {palabra}" + ("" if n == 1 else "s")


def _fmt_pct(aciertos: int, respondidas: int) -> str:
    if not respondidas:
        return "—%"
    return f"{100.0 * aciertos / respondidas:.0f}%"


def texto_stats(conn: sqlite3.Connection, dia: str) -> str:
    """Resumen para el chat: totales, hoy frente al objetivo, tests y fallos."""
    preguntas = conn.execute(
        "SELECT COUNT(*) AS total,"
        "       COALESCE(SUM(activa = 1), 0) AS activas,"
        "       COALESCE(SUM(activa = 2), 0) AS pendientes,"
        "       COALESCE(SUM(activa = 0), 0) AS desfasadas"
        "  FROM preguntas"
    ).fetchone()
    historial = conn.execute(
        "SELECT COUNT(*) AS veces, COALESCE(SUM(acierto), 0) AS aciertos FROM respuestas"
    ).fetchone()
    hoy = conn.execute(
        "SELECT COUNT(*) AS veces, COALESCE(SUM(acierto), 0) AS aciertos"
        "  FROM respuestas WHERE dia = ?",
        (dia,),
    ).fetchone()

    tests = conn.execute(
        "SELECT * FROM tests WHERE estado = 'cerrado'"
        " ORDER BY id DESC LIMIT ?",
        (LIMITE_TESTS,),
    ).fetchall()
    falladas = conn.execute(
        "SELECT id, enunciado, fallos FROM estadisticas"
        " WHERE fallos > 0 ORDER BY fallos DESC, id ASC LIMIT ?",
        (LIMITE_FALLADAS,),
    ).fetchall()

    lineas = [
        "📊 <b>Estadísticas</b>",
        "",
        f"🗃 {_plural(preguntas['total'], 'pregunta')} · "
        f"{_plural(preguntas['activas'], 'activa')} · "
        f"{preguntas['pendientes']} con imagen pendiente · "
        f"{_plural(preguntas['desfasadas'], 'desfasada')}",
        f"🗂 Respondidas: {historial['veces']} · aciertos "
        f"{historial['aciertos']} ({_fmt_pct(historial['aciertos'], historial['veces'])})",
        "",
        f"📅 Hoy ({dia}): {hoy['veces']}/{OBJETIVO_DIARIO} · "
        f"{_plural(hoy['aciertos'], 'acierto')} · "
        f"{_plural(hoy['veces'] - hoy['aciertos'], 'fallo')}",
        f"🎯 Objetivo diario: {OBJETIVO_DIARIO} = {OBJETIVO_DIARIO // 30} tests de 30",
        "",
        "🧪 Últimos tests:",
    ]

    if tests:
        for test in tests:
            etiqueta = {
                "apto": "🏅 APTO",
                "suspenso": "❌ SUSPENSO",
                "incompleto": "⏸ Incompleto",
            }.get(test["resultado"], "Sin clasificar")
            lineas.append(
                f" · #{test['id']} {etiqueta} — {test['aciertos']}✔ "
                f"{test['fallos']}✘ {test['sin_responder']}⏸ · "
                f"{_minutos(test['tiempo_s'])}"
            )
    else:
        lineas.append(" · ninguno todavía")

    lineas.append("")
    lineas.append("🔥 Más falladas:")
    if falladas:
        for posicion, pregunta in enumerate(falladas, 1):
            lineas.append(
                f" {posicion}. (#{pregunta['id']}, "
                f"{_plural(pregunta['fallos'], 'fallo')}) "
                f"{_esc(_cortar(pregunta['enunciado']))}"
            )
    else:
        lineas.append(" · ninguna, todo acertado")

    return "\n".join(lineas)
