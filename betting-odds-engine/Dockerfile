# Dockerfile
FROM python:3.11-slim-bookworm AS base

# bust cache on every build so stale scraper code never persists
ARG CACHE_BUST=1

RUN apt-get update && apt-get install -y --no-install-recommends --fix-missing \
    build-essential curl libpq-dev libnss3 libatk-bridge2.0-0 \
    libdrm2 libxkbcommon0 libgbm1 libasound2 libxss1 libxtst6 \
    libxrandr2 xvfb \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir --retries 5 --timeout 120 -r requirements.txt

# Install Playwright browsers
RUN python -m playwright install chromium --with-deps || true

# Copy ALL application code — do this last so code changes don't
# invalidate the expensive pip/playwright layers above
COPY . .

# Ensure all packages are recognised by Python
RUN touch workers/__init__.py core/__init__.py scrapers/__init__.py \
         db/__init__.py api/__init__.py 2>/dev/null || true

RUN useradd -m -u 1000 appuser && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000
CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
