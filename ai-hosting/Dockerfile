FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY gateway ./gateway
COPY site ./site

# Не root; /data — том с базой ключей и учётом токенов.
RUN useradd --system --uid 10001 gateway && mkdir /data && chown gateway /data
USER gateway
ENV GATEWAY_DB=/data/gateway.db SITE_DIR=/app/site
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4)" || exit 1

# Один воркер: лимиты запросов хранятся в памяти процесса (см. README, «Ограничения MVP»).
CMD ["uvicorn", "gateway.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers", "--no-access-log"]
