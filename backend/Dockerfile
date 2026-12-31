FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 FASTEMBED_CACHE_PATH=/models
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN useradd --create-home bus && mkdir /models && chown bus /models
COPY app ./app
USER bus
# Render sets PORT. Proxy headers let the rate limiter see real client addresses.
CMD ["sh", "-c", "exec uvicorn app.main:create_app --factory --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
