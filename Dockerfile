# Stage 1: 构建 React + TypeScript 极简工程控制台
FROM node:22-alpine AS frontend-builder
WORKDIR /app/frontend
COPY frontend/package*.json ./
RUN npm ci || npm install
COPY frontend/ ./
RUN npm run build

# Stage 2: Python 3.12 轻量运行 FastAPI + LangGraph + FastMCP + 托管静态前端
FROM python:3.12-slim
WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/backend

COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt

COPY backend/ ./backend/
COPY data/ ./data/
COPY --from=frontend-builder /app/frontend/dist ./frontend/dist

EXPOSE 8000

# 容器启动时若尚无本地 SQLite 库，自动初始化 7 张表与模拟数据后再启动 Uvicorn
CMD ["sh", "-c", "if [ ! -f /app/opspilot.db ]; then python -W ignore::SyntaxWarning -m app.db.seed; fi && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
