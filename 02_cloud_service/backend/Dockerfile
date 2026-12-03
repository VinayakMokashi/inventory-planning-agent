# Backend image: FastAPI + LangChain agent + Postgres driver.
# Build from the project root (the schema lives outside backend/):
#   docker build -f backend/Dockerfile -t inventory-backend .
FROM python:3.11-slim

# curl is for the docker-compose health check
RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Dependencies first, so a code change doesn't reinstall them
COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt

# Backend source and the database schema
COPY backend/ ./backend/
RUN mkdir -p /app/schema
COPY db/schema.sql /app/schema/schema.sql
WORKDIR /app/backend

ENV PYTHONUNBUFFERED=1 \
    SCHEMA_PATH=/app/schema/schema.sql

# Run as an ordinary user, not root
RUN useradd --create-home --uid 10001 app
USER app

EXPOSE 8000

# init_db.py is idempotent: it creates the schema and seeds sample data only if missing
CMD ["sh", "-c", "python init_db.py && uvicorn api:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
