# syntax=docker/dockerfile:1
FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PORT=8080

COPY --from=ghcr.io/astral-sh/uv:0.7 /uv /uvx /bin/

WORKDIR /app

# Install dependencies first for better layer caching.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY schemadoctor ./schemadoctor
COPY data ./data
COPY server.py README.md LICENSE ./

# Install the project itself (editable) so `schemadoctor` resolves everywhere.
RUN uv sync --frozen --no-dev

# Bake the synthetic database into the image (it is fictional demo data).
RUN uv run --no-dev python -m data.seed_toy_db

# Run as non-root.
RUN useradd --create-home --uid 10001 agent && chown -R agent:agent /app
USER agent

EXPOSE 8080
CMD ["uv", "run", "--no-dev", "python", "server.py"]
