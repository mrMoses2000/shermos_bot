FROM node:22-alpine AS cms
WORKDIR /ui
COPY mini-app/package*.json ./
RUN npm ci
COPY mini-app/src src
COPY mini-app/public public
COPY mini-app/index.html mini-app/tsconfig.json mini-app/vite.config.ts ./
RUN npm run build

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPENBLAS_NUM_THREADS=1 LP_NUM_THREADS=2
RUN apt-get update && apt-get install -y --no-install-recommends libegl1 libgl1 libgl1-mesa-dri libglu1-mesa ca-certificates fonts-paratype && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY src src
COPY utils utils
COPY config config
COPY migrations migrations
COPY run_worker.py .
COPY --from=cms /ui/dist mini-app/dist
USER 1000:1000
