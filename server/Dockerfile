FROM python:3.12.12-slim-bookworm

# ffmpeg: gallery thumbnail extraction (phase 2) and later recording work.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Runs as root on purpose. Docker Desktop's virtiofs enforces the Mac user's
# permissions on bind mounts, and files written by a non-root container user
# land on the Mac owned by a uid that does not exist there, which seals the
# app's 0600/0700 data files away from every container. Root-run containers
# write as the Mac user, so the restrictive modes work as intended.
RUN mkdir -p /data

EXPOSE 8090
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/api/health', timeout=5)"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8090", "--timeout-graceful-shutdown", "4"]
