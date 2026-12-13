# RegWatch review workspace
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    REGWATCH_OUT=/data/out \
    REGWATCH_HOST=0.0.0.0 \
    REGWATCH_PORT=8765

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY regwatch ./regwatch
COPY ui ./ui
COPY data ./data
COPY run_ui.py run_demo.py ./

# Run as a non-root user; outputs go to a mounted volume
RUN useradd --create-home --uid 10001 regwatch && mkdir -p /data/out && chown -R regwatch /data
USER regwatch
VOLUME ["/data/out"]
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import json,urllib.request,sys; h=json.load(urllib.request.urlopen('http://127.0.0.1:8765/api/health')); sys.exit(0 if h['status']=='ok' else 1)"

CMD ["python", "run_ui.py"]
