FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    HERB_DB_PATH=/app/data/pharmacopoeia.sqlite3 \
    HERB_CONFIG_PATH=/app/configs/dispense_rules.json \
    HERB_SAMPLE_DIR=/app/sample_data \
    HERB_HOST=0.0.0.0 \
    HERB_PORT=8000

WORKDIR /app

COPY pyproject.toml requirements.txt ./
COPY configs ./configs
COPY sample_data ./sample_data
COPY src ./src
COPY tests ./tests
COPY docs ./docs

RUN mkdir -p /app/data

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=5s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"

CMD ["python3", "-m", "herb_term_search.server", "--host", "0.0.0.0", "--port", "8000"]
