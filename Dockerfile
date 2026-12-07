FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    FILTER_DB_PATH=/app/var/filter_query.db \
    FILTER_CONFIG_DIR=/app/configs \
    FILTER_SAMPLE_DIR=/app/sample_data \
    PORT=8000

WORKDIR /app

COPY pyproject.toml requirements.txt ./
COPY configs ./configs
COPY sample_data ./sample_data
COPY src ./src
COPY docs ./docs
COPY tests ./tests

RUN mkdir -p /app/var

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=5s --retries=3 \
  CMD python3 -c "import urllib.request, os; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8000\")}/healthz', timeout=3)"

CMD ["python3", "-m", "membrane_filter_query.server", "--host", "0.0.0.0", "--port", "8000"]
