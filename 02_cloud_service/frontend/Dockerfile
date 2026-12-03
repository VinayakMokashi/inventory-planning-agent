# Frontend image: Gradio UI + an HTTP client. It never touches Postgres or the model.
# Build from the project root:
#   docker build -f frontend/Dockerfile -t inventory-frontend .
FROM python:3.11-slim

WORKDIR /app/frontend

COPY frontend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY frontend/ .

# Defaults for docker-compose; the cloud deployment passes the real backend URL.
ENV PORT=7860 \
    BACKEND_URL=http://backend:8000 \
    GRADIO_ANALYTICS_ENABLED=False \
    PYTHONUNBUFFERED=1

RUN useradd --create-home --uid 10001 app
USER app

EXPOSE 7860
CMD ["python", "app.py"]
