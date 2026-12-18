FROM python:3.12-slim

# ffmpeg joins speech chunks into one .m4a and reads its duration.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 READCAST_DATA_DIR=/data
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY readcast ./readcast
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh \
    && useradd --create-home --uid 1000 readcast \
    && mkdir -p /data && chown readcast:readcast /data
USER readcast

# Git commit this image was built from, reported by /health. Last, so a new commit
# doesn't invalidate the layers above.
ARG READCAST_COMMIT=unknown
ENV READCAST_COMMIT=$READCAST_COMMIT

VOLUME ["/data"]
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=3)"

ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["uvicorn", "readcast.main:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers"]
