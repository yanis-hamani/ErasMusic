FROM python:3.15-slim

WORKDIR /app

COPY requirements.txt .

RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/
COPY analytics_consumer/ ./analytics_consumer/
COPY analytics_producer/ ./analytics_producer/
COPY load_control/ ./load_control/
COPY grafana/ ./grafana/
COPY tests/ ./tests/

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--reload"]
