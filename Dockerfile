FROM python:3.12-slim
LABEL net.unraid.docker.icon="https://raw.githubusercontent.com/Jfb3rg/k4flow/main/app/static/ikon.png" \
      net.unraid.docker.webui="http://[IP]:[PORT:8080]/"
WORKDIR /srv
ENV DATA_DIR=/data PYTHONDONTWRITEBYTECODE=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && mkdir /data && chown 99:100 /data
COPY app app
USER 99:100
EXPOSE 8080
CMD ["gunicorn","--bind=0.0.0.0:8080","--workers=1","--threads=4","app.server:app"]
