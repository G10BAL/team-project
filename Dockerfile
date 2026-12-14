FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    RESONANCE_DB_PATH=/app/data/resonance.db

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg libopus0 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system app \
    && useradd --system --gid app --create-home app \
    && mkdir -p /app/data /music \
    && chown app:app /app/data

COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && python -m pip check

COPY bot ./bot
COPY recommender ./recommender
COPY experiments/synthetic.csv ./experiments/synthetic.csv
COPY database/initial_structure.sql ./database/initial_structure.sql
COPY database ./database

USER app

CMD ["python", "-m", "bot.main"]
