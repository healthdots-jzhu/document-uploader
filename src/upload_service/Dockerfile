FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TMPDIR=/data/tmp
WORKDIR /app
COPY requirements/ /tmp/requirements/
# Generated from uv.lock by scripts/lock.py: every package pinned and hash-checked.
RUN pip install --no-cache-dir --require-hashes --no-deps -r /tmp/requirements/upload.txt
COPY docsvc_common/ docsvc_common/
COPY upload_service/ upload_service/
RUN useradd --uid 10001 --no-create-home app && mkdir -p /data/tmp && chown app /data/tmp
USER app
EXPOSE 8080
# keep-alive > ALB idle timeout (120 s) avoids spurious 502s
CMD ["uvicorn", "upload_service.main:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "2", \
     "--proxy-headers", "--forwarded-allow-ips", "*", "--timeout-keep-alive", "130"]

