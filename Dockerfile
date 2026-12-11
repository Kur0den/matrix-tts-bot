FROM python:3.12-slim

# uv（ビルド時だけ使う）
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

WORKDIR /app

# 依存だけ先に入れて、コードを変えてもレイヤを使い回せるようにする
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --extra e2e --no-install-project

COPY ttbot ./ttbot
COPY config.example.toml ./

ENV PATH="/app/.venv/bin:$PATH"

ENTRYPOINT ["python", "-m", "ttbot"]
CMD ["--config", "/app/config.toml"]
