# ax6-capture container image
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# Create non-root user and data dirs
RUN useradd --system --create-home --shell /usr/sbin/nologin ax6 \
    && mkdir -p /data/state /data/data \
    && chown -R ax6:ax6 /data

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY src/ ./src/

RUN pip install --no-cache-dir .

VOLUME ["/data"]

USER ax6

WORKDIR /data

# Healthcheck: exercise the router client via CLI (no network dependency to MQTT)
HEALTHCHECK --interval=60s --timeout=15s --start-period=30s --retries=3 \
    CMD ["ax6capture", "devices", "--healthcheck"]

ENTRYPOINT ["ax6capture"]
CMD ["watch"]
