FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    DATA_DIR=/data

RUN pip install --no-cache-dir uv

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY src ./src
RUN uv sync --frozen --no-dev

COPY character ./character
COPY references ./references
COPY models ./models
COPY assets ./assets

ENV PATH="/app/.venv/bin:$PATH"
CMD ["sh", "-c", "exec uvicorn keira.app:app --host 0.0.0.0 --port ${PORT:-8000}"]
