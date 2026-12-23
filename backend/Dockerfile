FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# fonts-noto-cjk 用于 PDF 导出中的中文渲染
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-noto-cjk curl \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml ./
COPY app ./app
COPY alembic ./alembic
COPY alembic.ini ./
COPY eval ./eval
COPY scripts ./scripts

RUN pip install ".[postgres]"

EXPOSE 8000

# api 容器：先执行迁移再启动服务；worker 容器在 compose 中覆盖 command 为 python -m app.worker_main
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
