# Stage 1: Build React + Vite UI (dual-mode: Harnessly App View + Standalone Web)
FROM node:22-alpine AS ui-builder
WORKDIR /build
COPY package.json ./
RUN npm install --no-audit --no-fund
COPY index.html tsconfig.json vite.config.ts ./
COPY src ./src
RUN npm run build

# Stage 2: Python 3.12 FastAPI + Streamable HTTP MCP Policy Firewall Server
FROM python:3.12-slim
WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/backend \
    PAYOPS_DB_PATH=/data/payops.db

RUN mkdir -p /data

COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt

COPY backend ./backend
COPY harnessly ./harnessly
COPY skills ./skills
COPY evals ./evals
COPY instructions.md ./instructions.md
COPY --from=ui-builder /build/ui ./ui

EXPOSE 8080

HEALTHCHECK --interval=15s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz')"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
