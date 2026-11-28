# MILLION-X bot - same code as inside the Android app (bot/src/mxbot).
ARG BASE_IMAGE=python:3.12-slim
FROM ${BASE_IMAGE}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
RUN pip install ".[data,yaml]"
COPY config ./config

# non-root user; data/ (database, logs, reports, market data) is a volume
RUN useradd --create-home --uid 1000 mxbot && mkdir -p /app/data && chown -R mxbot:mxbot /app
USER mxbot

ENTRYPOINT ["mxbot"]
CMD ["--help"]
