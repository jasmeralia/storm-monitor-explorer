FROM python:3.13-slim@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534

COPY --from=ghcr.io/astral-sh/uv:0.11.18@sha256:78bc42400d77b0678ba95765305c826652ed5431f399257271dda681d0318f03 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-install-project --no-dev
COPY --chmod=0755 src/ src/
RUN uv sync --locked --no-dev \
    && useradd --system --uid 1001 --no-create-home appuser
USER 1001

ARG REPO_RELEASE_VERSION=""
ARG VCS_REF=""
ARG BUILD_DATE=""
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:$PATH" \
    ENV_FILE=/app/.env \
    APP_VERSION=${REPO_RELEASE_VERSION}
LABEL org.opencontainers.image.version=${REPO_RELEASE_VERSION} \
      org.opencontainers.image.revision=${VCS_REF} \
      org.opencontainers.image.created=${BUILD_DATE}
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4); sys.exit(0)"]
CMD ["python", "-m", "storm_monitor_explorer", "serve"]
