# syntax=docker/dockerfile:1

FROM python:3.14.10-slim@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f AS builder

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

RUN pip install --no-cache-dir uv==0.13.9

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
RUN uv sync --frozen --no-dev \
    && uv run --no-dev pybabel compile -d src/pr_point/locales -D messages

FROM python:3.14.10-slim@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH=/app/src \
    HEALTH_HOST=0.0.0.0 \
    HEALTH_PORT=8080

RUN groupadd --system --gid 1001 prpoint \
    && useradd --system --uid 1001 --gid prpoint --home-dir /app prpoint

WORKDIR /app

COPY --from=builder --chown=prpoint:prpoint /app/.venv /app/.venv
COPY --chown=prpoint:prpoint src ./src
COPY --chown=prpoint:prpoint alembic.ini ./
COPY --chown=prpoint:prpoint migrations ./migrations
COPY --chown=prpoint:prpoint pyproject.toml README.md ./

USER prpoint

EXPOSE 8080

CMD ["pr-point-bot"]
