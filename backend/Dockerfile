FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends \
    curl poppler-utils tesseract-ocr && \
    rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir pip==26.2.2 setuptools==84.2.1 wheel==0.48.0 && \
    pip install --no-cache-dir -r requirements.txt

COPY src/ ./src/

RUN useradd --system --uid 10001 clarium && \
    mkdir -p /app/uploads && chown clarium /app/uploads
USER 10001

EXPOSE 8000

# Worker processes share metrics through this directory, emptied at each start.
# Set here rather than with ENV: the worker shares this image and must not use it.
CMD ["sh", "-c", "export PROMETHEUS_MULTIPROC_DIR=/tmp/metrics && rm -rf /tmp/metrics && mkdir -p /tmp/metrics && exec uvicorn src.main:app --host 0.0.0.0 --port 8000 --workers 2"]
