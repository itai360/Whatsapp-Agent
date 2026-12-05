# Agent service + MCP server + CLI (Python).
# Optional build args:
#   INSTALL_OCR=true    tesseract with Hebrew + English data (image / scanned PDF text)
#   INSTALL_VOICE=true  faster-whisper for local voice-note transcription
FROM python:3.13-slim
ARG INSTALL_OCR=false
ARG INSTALL_VOICE=false
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy \
    PATH=/opt/venv/bin:$PATH
RUN if [ "$INSTALL_OCR" = "true" ]; then \
      apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-heb tesseract-ocr-eng \
      && rm -rf /var/lib/apt/lists/*; fi \
 && pip install --no-cache-dir uv \
 && useradd --uid 10001 --user-group --create-home --shell /usr/sbin/nologin chief \
 && mkdir -p /data/store && chown -R 10001:10001 /data && chmod 700 /data
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN EXTRAS=""; \
    if [ "$INSTALL_OCR" = "true" ]; then EXTRAS="$EXTRAS --extra ocr"; fi; \
    if [ "$INSTALL_VOICE" = "true" ]; then EXTRAS="$EXTRAS --extra voice"; fi; \
    uv sync --frozen --no-dev --no-install-project $EXTRAS
COPY main.py ./
COPY chief ./chief
RUN uv sync --frozen --no-dev $( [ "$INSTALL_OCR" = "true" ] && echo --extra ocr ) $( [ "$INSTALL_VOICE" = "true" ] && echo --extra voice )
USER 10001:10001
ENV DATA_DIR=/data STORE_DIR=/data/store HOME=/home/chief
VOLUME ["/data"]
HEALTHCHECK --interval=60s --timeout=10s --start-period=60s --retries=3 CMD ["chief", "health"]
ENTRYPOINT ["chief"]
CMD ["serve"]
