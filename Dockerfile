FROM python:3.12-slim

ARG APP_USER=appuser
RUN useradd -m -u 1000 ${APP_USER}

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY flask_test_analytics_app.py /app/flask_test_analytics_app.py


# Директории для шаблонов/статических (если есть)
COPY templates/ /app/templates/
COPY static/ /app/static/

RUN mkdir -p /app/data && chown -R ${APP_USER}:${APP_USER} /app
USER ${APP_USER}

ENV APP_DATA_DIR=/app/data \
    PYTHONUNBUFFERED=1

EXPOSE 5000

