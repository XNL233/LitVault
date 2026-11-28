FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    LITVAULT_DATA_DIR=/data \
    LITVAULT_HOST=0.0.0.0 \
    LITVAULT_PORT=8862

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY web ./web

RUN mkdir -p /data
VOLUME ["/data"]
EXPOSE 8862

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8862/api/health', timeout=4).status==200 else 1)"

CMD ["python", "-m", "app.main"]
