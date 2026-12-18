FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SENTINEL_DB_PATH=/app/data/sentinel_state.db \
    SENTINEL_OUTPUT_DIR=/app/output

WORKDIR /app

# Pure Python stdlib package — zero third-party pip installs required.
COPY pyproject.toml LICENSE README.md ./
COPY sentinel/ ./sentinel/
COPY config/ ./config/
COPY fixtures/ ./fixtures/

RUN useradd --create-home --shell /bin/sh sentinel \
    && mkdir -p /app/data /app/output \
    && chown -R sentinel:sentinel /app

USER sentinel

VOLUME ["/app/data", "/app/output"]

ENTRYPOINT ["python", "-m", "sentinel.cli"]
CMD ["demo", "--output-dir", "/app/output/demo"]
