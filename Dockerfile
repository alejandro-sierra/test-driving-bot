FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Europe/Madrid

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 bot \
    && useradd --uid 10001 --gid bot --create-home --home-dir /home/bot bot

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=bot:bot schema.sql ./
COPY --chown=bot:bot dgt_bot ./dgt_bot
COPY --chown=bot:bot semilla/data_B.json semilla/preguntas_2013_2018.json ./semilla/

RUN mkdir -p /data && chown bot:bot /data

USER bot:bot
VOLUME ["/data"]
CMD ["python", "-m", "dgt_bot", "bot"]
