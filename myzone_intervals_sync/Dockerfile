FROM ghcr.io/home-assistant/base:latest

LABEL \
  org.opencontainers.image.title="Myzone to intervals.icu sync" \
  org.opencontainers.image.source="https://github.com/filcole/myzone-intervals-sync"

RUN apk add --no-cache python3 py3-pip
COPY requirements.txt /app/requirements.txt
RUN python3 -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir -r /app/requirements.txt
COPY app /app/app
WORKDIR /app
CMD ["/opt/venv/bin/python", "-m", "app.main"]
