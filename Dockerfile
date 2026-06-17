FROM python:3.12-slim AS base

WORKDIR /app

COPY src/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

FROM base AS final

WORKDIR /app

COPY src/ .

RUN mkdir -p data

ENV PYTHONUNBUFFERED=1

CMD ["python", "main.py"]
