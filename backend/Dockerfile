FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends \
    curl poppler-utils tesseract-ocr && \
    rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
# The installers are only needed here. pip bundles its own copies of urllib3,
# msgpack and setuptools, which would otherwise ship, unused, in the image.
RUN pip install --no-cache-dir -r requirements.txt && \
    pip uninstall -y setuptools wheel pip

COPY src/ ./src/

RUN useradd --system --uid 10001 clarium && \
    mkdir -p /app/uploads && chown clarium /app/uploads
USER 10001

EXPOSE 8000

# Worker processes share metrics through this directory, emptied at each start.
# Set here rather than with ENV: the worker shares this image and must not use it.
CMD ["sh", "-c", "export PROMETHEUS_MULTIPROC_DIR=/tmp/metrics && rm -rf /tmp/metrics && mkdir -p /tmp/metrics && exec uvicorn src.main:app --host 0.0.0.0 --port 8000 --workers 2"]
