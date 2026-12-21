FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 TIKTOKEN_CACHE_DIR=/opt/encodings
WORKDIR /app

FROM base AS packages
COPY requirements-rag.lock .
RUN --mount=type=cache,target=/root/.cache/pip pip install --disable-pip-version-check --prefix=/install -r requirements-rag.lock

# tiktoken 校验公开词表的固定 SHA-256，实验离线运行时不再下载。
RUN PYTHONPATH=/install/lib/python3.12/site-packages python -c "import tiktoken; tiktoken.get_encoding('cl100k_base')"

FROM base AS runtime
RUN useradd --no-create-home --uid 10001 esg
COPY --from=packages /install /usr/local
COPY --from=packages /opt/encodings /opt/encodings
COPY src/ src/
COPY migrations/ migrations/
COPY tests/ tests/
USER 10001
CMD ["python","-m","uvicorn","src.rag.api:app","--host","0.0.0.0","--port","8000","--no-access-log","--no-proxy-headers","--timeout-graceful-shutdown","25"]
