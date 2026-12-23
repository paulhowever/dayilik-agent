# A slim image, TZ inside, non-root, data on a mounted volume.
# Stages: deps (locked runtime dependencies), then test (dev tools: ruff, pytest, pyright; autoupdate.sh builds it
# first and stops on a failure) and runtime, the default last stage that docker compose runs.
FROM python:3.12-slim AS deps

ENV TZ=Europe/Moscow \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    MPLCONFIGDIR=/tmp/mpl

RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.12.17 /uv /usr/local/bin/uv

WORKDIR /app

# Dependencies first (cached layer), exactly as locked. VOICE=1 adds faster-whisper (small int8, 1 thread:
# ≈0.6 GB RAM once the first voice message loads it, more while a long record is decoded).
ARG VOICE=0
COPY pyproject.toml uv.lock .python-version ./
# The uv cache is a BuildKit cache mount: downloaded wheels stay out of the layer (only the venv is in it).
RUN --mount=type=cache,target=/root/.cache/uv \
    if [ "$VOICE" = "1" ]; then EXTRA="--extra voice"; else EXTRA=""; fi \
    && uv sync --frozen --no-dev --no-install-project $EXTRA

# matplotlib builds its font cache once here, not on the first monthly digest.
RUN python -c "import matplotlib; matplotlib.use('Agg'); import matplotlib.pyplot" && chmod -R a+rwX /tmp/mpl


FROM deps AS test
# --inexact keeps the runtime packages (and the voice extra, if any) installed above.
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --only-group dev --inexact --no-install-project
COPY planner ./planner
COPY scripts ./scripts
COPY tests ./tests
COPY deploy ./deploy
COPY .env.example ./
# The fixed order: this run is the deploy gate when CI does not answer; CI shuffles it on every push (pytest-randomly).
RUN ruff check planner tests && python -m pytest -q -p no:cacheprovider -p no:randomly
# pyright against its baseline, as CI runs it. The pip package fetches its node and the npm pyright on the
# first run: a cache mount keeps them out of the layer and off the network next time.
COPY pyright_baseline.json ./
RUN --mount=type=cache,target=/root/.cache/pyright-python python -m scripts.typecheck


FROM deps AS runtime
COPY planner ./planner
COPY scripts ./scripts

RUN useradd --create-home --uid 10001 planner && mkdir -p /app/data && chown -R planner:planner /app
USER planner

# The whisper model (VOICE=1, ≈0.5 GB for small) is cached on the data volume, not in the image or in HOME:
# compose runs the container as the host user, whose HOME (/) is not writable.
ENV DB_PATH=/app/data/planner.db \
    DATA_DIR=/app/data \
    HF_HOME=/app/data/hf \
    HOME=/tmp

CMD ["python", "-m", "planner"]
