# The page
FROM node:22-slim AS web
WORKDIR /app/web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY config /app/config
COPY web ./
RUN npm run build

# The server, which also serves the page
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY server/requirements.txt server/
RUN pip install --no-cache-dir -r server/requirements.txt
COPY config config
COPY server server
COPY --from=web /app/web/dist web/dist
USER 1000:1000
# Exec form: the server itself must receive the stop signal, to stop the oven first
CMD ["python", "server/main.py"]
