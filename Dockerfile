# syntax=docker/dockerfile:1
# Multi-stage build for the mastodon_mock server (FastAPI + bundled /_ui/ SPA).
#
# Compile the UI with the same Node major as ui/package.json and .nvmrc.
FROM node:26-bookworm-slim AS ui
WORKDIR /src/ui
COPY ui/package.json ui/package-lock.json ./
RUN npm ci
COPY ui/ ./
RUN npm run build

FROM python:3.13-slim AS build
RUN pip install --no-cache-dir build
WORKDIR /src
COPY . .
COPY --from=ui /src/mastodon_mock/_ui_dist/ mastodon_mock/_ui_dist/
# Without npm, the Hatch hook checks for and packages the prebuilt UI.
RUN python -m build --wheel --outdir /dist

FROM python:3.13-slim AS runtime

LABEL maintainer="matthewdeanmartin@gmail.com"
LABEL org.opencontainers.image.title="mastodon_mock"
LABEL org.opencontainers.image.description="Stateful Mastodon mock server (REST API + bundled web UI) backed by a minimal SQLite database"
LABEL org.opencontainers.image.source="https://github.com/matthewdeanmartin/mastodon_mock"
LABEL org.opencontainers.image.licenses="MIT"

WORKDIR /app

# Non-root user for runtime isolation.
RUN useradd --create-home --shell /bin/bash appuser

# System-wide venv on PATH.
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Install just the built wheel — no Node, no source tree in the final image.
RUN --mount=from=build,source=/dist,target=/dist \
    pip install --no-cache-dir /dist/*.whl

USER appuser

# PaaS hosts (Render/Railway/Koyeb/...) inject $PORT; the CLI reads $PORT/$HOST when no
# --port/--host flag is given (see mastodon_mock/cli.py). Default to a public bind so the
# container is reachable; override the command to customize.
ENV PORT=8000
EXPOSE 8000

ENTRYPOINT ["mastodon_mock"]
CMD ["serve", "--host", "0.0.0.0"]
