# Playwright's image ships Chromium and its system libraries for amd64 and arm64.
FROM mcr.microsoft.com/playwright/python:v1.66.0-noble

LABEL \
  org.opencontainers.image.title="Myzone to intervals.icu sync" \
  org.opencontainers.image.source="https://github.com/filcole/ha-addons-intervals-icu"

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir --break-system-packages -r requirements.txt
COPY config.yaml ./config.yaml
COPY app ./app
CMD ["python3", "-m", "app.main"]
