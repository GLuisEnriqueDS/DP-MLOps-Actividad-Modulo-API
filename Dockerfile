FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py linear_regression.joblib ./

# Cloud Run define PORT; en local se usa 8080
CMD exec uvicorn main:app --host 0.0.0.0 --port ${PORT:-8080}
