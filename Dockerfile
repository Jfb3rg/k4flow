FROM python:3.12-slim-trixie
ARG REVISION=local
ARG VERSION=0.24.16
LABEL org.opencontainers.image.source="https://github.com/Jfb3rg/k4flow" \
      org.opencontainers.image.version="$VERSION" \
      org.opencontainers.image.revision="$REVISION" \
      org.opencontainers.image.title="K4Flow"
LABEL net.unraid.docker.icon="https://raw.githubusercontent.com/Jfb3rg/k4flow/main/app/static/ikon.png" \
      net.unraid.docker.webui="http://[IP]:[PORT:8080]/"
WORKDIR /srv
ENV DATA_DIR=/data PYTHONDONTWRITEBYTECODE=1
COPY requirements.txt VERSION .
RUN apt-get update && apt-get upgrade -y --no-install-recommends && apt-get install -y --no-install-recommends libcairo2 fonts-liberation fonts-dejavu-core poppler-utils tesseract-ocr tesseract-ocr-eng tesseract-ocr-swe util-linux libseccomp2 && rm -rf /var/lib/apt/lists/*
RUN python -m pip install --no-cache-dir --upgrade pip==26.3.1 && python -m pip install --no-cache-dir -r requirements.txt && mkdir /data && chown 99:100 /data
COPY app app
ENV XDG_CACHE_HOME=/tmp/k4flow-cache
USER 99:100
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s CMD ["python","-c","import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=3)"]
CMD ["gunicorn","--bind=0.0.0.0:8080","--umask=63","--workers=1","--threads=4","app.server:app"]
