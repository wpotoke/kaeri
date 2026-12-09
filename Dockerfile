FROM node:24-alpine AS frontend
WORKDIR /src
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ .
RUN npm run build

FROM python:3.11-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 VOICE_MODEL_DIR=/app/.models
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 libsndfile1 \
    && rm -rf /var/lib/apt/lists/*
COPY backend/requirements*.txt ./backend/
RUN pip install --no-cache-dir -r backend/requirements.txt -r backend/requirements-voice.txt
COPY backend/kaeri ./backend/kaeri
COPY --from=frontend /src/dist ./frontend/dist
WORKDIR /app/backend
EXPOSE 8080
CMD ["uvicorn", "kaeri.app:app", "--host", "0.0.0.0", "--port", "8080"]
