# Consent-Forensics API image. Build from the REPOSITORY ROOT so shared/, ai_pipeline/, data/, and backend/ are in context:
#   docker build -f backend/Dockerfile -t consent-forensics-api .
#   docker run -p 8000:8000 --env-file backend/.env consent-forensics-api

FROM python:3.11-slim-bookworm AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PORT=8000

# Fonts: DejaVu (Latin + ₹ + mono digests) and Noto (Devanagari for Hindi summaries).
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-dejavu-core fonts-noto-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv

COPY backend/requirements.txt ./requirements.txt
RUN pip install -r requirements.txt

COPY shared ./shared
COPY ai_pipeline ./ai_pipeline
COPY data ./data
COPY backend/app ./app
COPY backend/tests ./tests

RUN useradd --create-home --uid 10001 app && chown -R app:app /srv
USER app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8000\")}/health', timeout=4)"

# Single worker per container keeps the in-process preset seeder and analysis semaphore simple;
# scale horizontally (Render instances) instead. Graceful shutdown lets in-flight analyses finish.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*' --timeout-graceful-shutdown 30 --timeout-keep-alive 75 --no-access-log"]
