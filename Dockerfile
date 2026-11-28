FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Europe/Moscow \
    MUSIC_LIBRARY_PATH=/music/Library

ARG VCS_REF=unknown
LABEL org.opencontainers.image.source="https://github.com/snikitin-de/Music-Library" \
      org.opencontainers.image.revision="${VCS_REF}"

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        ffmpeg \
        libchromaprint-tools \
        tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt requirements-shazam.txt ./
RUN pip install -r requirements.txt -r requirements-shazam.txt

COPY beets-config.truenas.yaml ./beets-config.yaml
COPY scripts ./scripts

RUN mkdir -p /app/reports /config/beets /music/Library

EXPOSE 8765

ENTRYPOINT ["python", "scripts/docker_entrypoint.py"]
CMD ["python", "scripts/report_server.py", "--host", "0.0.0.0", "--port", "8765"]
