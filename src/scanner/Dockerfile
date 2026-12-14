FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements/ /tmp/requirements/
# Generated from uv.lock by scripts/lock.py: every package pinned and hash-checked.
RUN pip install --no-cache-dir --require-hashes --no-deps -r /tmp/requirements/scanner.txt
COPY docsvc_common/ docsvc_common/
COPY scanner/__init__.py scanner/clamd.py scanner/worker.py scanner/
USER 10001
CMD ["python", "-m", "scanner.worker"]

