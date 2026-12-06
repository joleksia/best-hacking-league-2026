# Łącznik v2: one small image, the web portal and the autopilot in one process.
# Build from the v2 folder:  docker build -t lacznik:v2 v2      (or: docker compose -f v2/compose.yml up -d)
FROM python:3.13-slim-trixie

WORKDIR /app
COPY requirements.txt /app/v2/requirements.txt
RUN pip install --no-cache-dir -r /app/v2/requirements.txt
COPY . /app/v2

ENV LACZNIK_V2_DATA_DIR=/data PYTHONUNBUFFERED=1
VOLUME ["/data"]
EXPOSE 8090

# first start on an empty volume: load the demo data (LACZNIK_V2_SEED=0 to start empty)
CMD ["sh", "-c", "[ -f /data/lacznik.db ] || [ \"$LACZNIK_V2_SEED\" = 0 ] || python -m v2.seed; exec python -m v2.web --host 0.0.0.0 --port 8090"]
