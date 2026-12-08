FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl ca-certificates git passwd \
    && rm -rf /var/lib/apt/lists/*
RUN git config --system --add safe.directory /workspace/repo

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY policies ./policies
COPY missions ./missions

RUN mkdir -p /app/data/logs /app/data/checkpoints

RUN groupadd --system --gid 10001 agent \
    && useradd --system --uid 10001 --gid agent --home-dir /home/agent --create-home agent \
    && chown -R 10001:10001 /app/data

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DATABASE_URL=sqlite:////app/data/agent.db \
    DATA_DIR=/app/data \
    LOGS_DIR=/app/data/logs \
    WORKSPACE_PATH=/workspace/repo/product \
    POLICIES_PATH=policies/safety.yaml

USER 10001:10001

EXPOSE 8080

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
