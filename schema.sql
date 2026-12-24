PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS preguntas (
  id INTEGER PRIMARY KEY,
  hash TEXT NOT NULL UNIQUE,
  enunciado TEXT NOT NULL,
  opcion_a TEXT NOT NULL,
  opcion_b TEXT NOT NULL,
  opcion_c TEXT NOT NULL,
  correcta TEXT NOT NULL CHECK (correcta IN ('a','b','c')),
  explicacion TEXT,
  imagen_url TEXT,
  fuente_url TEXT NOT NULL,
  fecha_publicacion TEXT,
  descargada_en TEXT NOT NULL DEFAULT (datetime('now')),
  activa INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS respuestas (
  id INTEGER PRIMARY KEY,
  pregunta_id INTEGER NOT NULL REFERENCES preguntas(id),
  elegida TEXT NOT NULL CHECK (elegida IN ('a','b','c')),
  acierto INTEGER NOT NULL CHECK (acierto IN (0,1)),
  dia TEXT NOT NULL,            -- fecha local Europe/Madrid, YYYY-MM-DD
  respondida_en TEXT NOT NULL DEFAULT (datetime('now')),
  test_id INTEGER REFERENCES tests(id)  -- NULL en el historial previo al modo examen
);
CREATE INDEX IF NOT EXISTS idx_resp ON respuestas(pregunta_id, id);
-- Una respuesta por pregunta y test. En SQLite los NULL son distintos entre sí,
-- así que las filas antiguas (test_id = NULL) no chocan entre ellas.
CREATE UNIQUE INDEX IF NOT EXISTS idx_resp_test ON respuestas(test_id, pregunta_id);

CREATE TABLE IF NOT EXISTS tests (
  id INTEGER PRIMARY KEY,
  estado TEXT NOT NULL DEFAULT 'activo' CHECK (estado IN ('activo','pausado','cerrado')),
  creado_en TEXT NOT NULL,              -- UTC, para calcular el tiempo restante
  cerrado_en TEXT,
  duracion_s INTEGER NOT NULL DEFAULT 1800,
  pausado_en TEXT,                      -- UTC de la última pausa (si está pausado)
  pausa_total_s INTEGER NOT NULL DEFAULT 0,
  aviso_15 INTEGER NOT NULL DEFAULT 0,  -- flags: no repetir avisos tras un reinicio
  aviso_5 INTEGER NOT NULL DEFAULT 0,
  aviso_1 INTEGER NOT NULL DEFAULT 0,
  mensaje_id INTEGER,                   -- pregunta en curso (para ocultar/restaurar botones)
  resultado TEXT CHECK (resultado IS NULL OR resultado IN ('apto','suspenso','incompleto')),
  aciertos INTEGER,
  fallos INTEGER,
  sin_responder INTEGER,
  tiempo_s INTEGER
);

CREATE TABLE IF NOT EXISTS test_preguntas (
  test_id INTEGER NOT NULL REFERENCES tests(id) ON DELETE CASCADE,
  pregunta_id INTEGER NOT NULL REFERENCES preguntas(id),
  posicion INTEGER NOT NULL,
  elegida TEXT CHECK (elegida IS NULL OR elegida IN ('a','b','c')),  -- NULL = sin responder
  acierto INTEGER CHECK (acierto IS NULL OR acierto IN (0,1)),       -- NULL = sin responder
  respondida_en TEXT,
  saltada INTEGER NOT NULL DEFAULT 0,  -- 1 = el usuario la saltó (vuelve a aparecer)
  PRIMARY KEY (test_id, posicion)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_tp_unica ON test_preguntas(test_id, pregunta_id);

CREATE VIEW IF NOT EXISTS estadisticas AS
WITH ultimo_fallo AS (
  SELECT pregunta_id, MAX(id) AS id FROM respuestas WHERE acierto = 0 GROUP BY pregunta_id
), racha AS (
  SELECT r.pregunta_id, COUNT(*) AS racha, COUNT(DISTINCT r.dia) AS dias
  FROM respuestas r LEFT JOIN ultimo_fallo f USING (pregunta_id)
  WHERE r.id > COALESCE(f.id, 0) GROUP BY r.pregunta_id
), totales AS (
  SELECT pregunta_id, COUNT(*) AS veces, SUM(acierto) AS aciertos, MAX(id) AS ultima_id
  FROM respuestas GROUP BY pregunta_id
)
SELECT p.id, p.enunciado, p.fuente_url, p.fecha_publicacion,
  COALESCE(t.veces,0) AS veces,
  COALESCE(t.aciertos,0) AS aciertos,
  COALESCE(t.veces - t.aciertos,0) AS fallos,
  ROUND(100.0 * t.aciertos / t.veces, 1) AS pct_acierto,
  u.acierto AS ultimo_acierto,
  u.respondida_en AS ultima_vez_utc,
  COALESCE(ra.racha,0) AS racha,
  CASE WHEN p.activa = 0 THEN 'desfasada'
       WHEN p.activa = 2 THEN 'imagen pendiente'
       WHEN t.veces IS NULL THEN 'nueva'
       WHEN u.acierto = 0 THEN 'fallada'
       WHEN ra.dias >= 3 THEN 'dominada'
       ELSE 'en repaso' END AS estado
FROM preguntas p
LEFT JOIN totales t ON t.pregunta_id = p.id
LEFT JOIN respuestas u ON u.id = t.ultima_id
LEFT JOIN racha ra ON ra.pregunta_id = p.id
WHERE p.activa = 1 OR COALESCE(t.veces, 0) > 0;
