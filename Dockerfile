FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY requirements.txt .
RUN pip install --no-cache-dir google-cloud-bigquery requests PyYAML
COPY collector ./collector
COPY config.yaml .
ENTRYPOINT ["python", "-m", "collector"]
CMD ["daily"]
