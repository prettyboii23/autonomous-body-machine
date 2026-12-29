# Autonomous Body Machine — free-tier container (Render Free / Railway Free / Oracle Always Free)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8000 \
    BODY_DB_PATH=/app/body_memory.db \
    GOOGLE_GENAI_USE_VERTEXAI=FALSE

WORKDIR /app

# Python stack + headless Chromium shell with all system libraries.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && playwright install --with-deps --only-shell chromium

COPY body_machine ./body_machine

EXPOSE 8000

# Render injects PORT (its default is 10000); plain Docker falls back to 8000.
CMD ["sh", "-c", "exec uvicorn body_machine.bridge:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
