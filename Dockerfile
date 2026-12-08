ARG PYTHON_IMAGE=python:3.12-slim
FROM ${PYTHON_IMAGE}
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 OMP_NUM_THREADS=4
RUN apt-get update && apt-get install -y --no-install-recommends poppler-utils \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install torch==2.15.0 --index-url https://download.pytorch.org/whl/cpu \
    && pip install -r requirements.txt
COPY app ./app
COPY static ./static
COPY assets ./assets
COPY run.py run_mcp.py ./
RUN useradd --create-home --uid 10001 courseapp \
    && mkdir -p /app/data /models \
    && chown -R courseapp:courseapp /app /models
USER courseapp
EXPOSE 8766
HEALTHCHECK --interval=15s --timeout=3s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8766/api/health', timeout=2)" || exit 1
CMD ["python", "run.py", "--host", "0.0.0.0", "--port", "8766"]
