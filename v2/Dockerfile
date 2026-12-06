# Łącznik v2: one small image, the web portal and the autopilot in one process.
# Optional (the demo runs locally with make). Build from the repository root:
#   docker build -t lacznik:v2 v2
#   docker run -p 8090:8090 -v "$PWD/.env:/app/.env:ro" -v lacznik-v2-data:/data lacznik:v2
# Mount .env as a file (v2 reads it itself); --env-file would keep inline '# comments' in the values.
FROM python:3.13-slim-trixie

WORKDIR /app
COPY requirements.txt /app/v2/requirements.txt
RUN pip install --no-cache-dir -r /app/v2/requirements.txt
COPY . /app/v2

ENV LACZNIK_V2_DATA_DIR=/data PYTHONUNBUFFERED=1
VOLUME ["/data"]
EXPOSE 8090

# first start on an empty volume: load the demo data (LACZNIK_V2_SEED=0 to start empty)
CMD ["sh", "-c", "[ -f /data/lacznik.db ] || [ \"$LACZNIK_V2_SEED\" = 0 ] || python -m v2 seed; exec python -m v2 serve --host 0.0.0.0 --port 8090"]
