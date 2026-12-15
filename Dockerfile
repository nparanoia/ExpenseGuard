FROM node:22-slim AS frontend-builder

WORKDIR /build

COPY frontend/enterprise/package*.json ./frontend/enterprise/
RUN cd frontend/enterprise && npm install --no-audit --no-fund
COPY frontend/enterprise ./frontend/enterprise
RUN cd frontend/enterprise && npm run build

COPY frontend/personal/package*.json ./frontend/personal/
RUN cd frontend/personal && npm install --no-audit --no-fund
COPY frontend/personal ./frontend/personal
RUN cd frontend/personal && npm run build

FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY backend ./backend
COPY --from=frontend-builder /build/frontend/enterprise/dist ./frontend/enterprise/dist
COPY --from=frontend-builder /build/frontend/enterprise/index.html ./frontend/enterprise/index.html
COPY --from=frontend-builder /build/frontend/personal/dist ./frontend/personal/dist
COPY --from=frontend-builder /build/frontend/personal/index.html ./frontend/personal/index.html

ENV PYTHONPATH=/app
ENV PYTHONUNBUFFERED=1

EXPOSE 8002 8010
