FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml README.md ./
COPY laylife ./laylife
COPY adapters ./adapters
RUN python -m pip install --no-cache-dir '.[api]'

USER 10001:10001
CMD ["python", "-m", "uvicorn", "laylife.api:app", "--host", "0.0.0.0", "--port", "8765", "--no-access-log"]
