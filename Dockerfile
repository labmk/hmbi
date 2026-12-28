# syntax=docker/dockerfile:1.7

# ===== Stage 1: Frontend build =====
FROM docker.io/library/node:22-bookworm AS frontend

WORKDIR /app/web

COPY web/package*.json ./
RUN npm ci --no-audit --no-fund

COPY web/ ./
RUN npm run build

# ===== Stage 2: Python runtime =====
FROM docker.io/library/python:3.13-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# PNG export is SVG rasterised by resvg: no browser, no script, no network.
# Chromium + Playwright were ~0.5 GB of the 1.4 GB image for one picture
# (hmbi#8, option C). DejaVu covers Cyrillic, which the family's text needs.
# upgrade: the base image is rebuilt on its own schedule, and a Trivy scan of
# 1.3.0 found 45 Debian fixes it had not picked up yet, 3 of them CRITICAL
# (perl-base). Build with --pull as well (docs/security-pass.md).
# Tesseract reads a photo for a model that takes text only (local Ollama); a
# hosted model is sent the picture itself. Up to 1.25 the image carried
# pytesseract and not the binary, and every photo upload was a 500.
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends \
    resvg \
    fonts-dejavu-core \
    tesseract-ocr \
    tesseract-ocr-deu \
    tesseract-ocr-rus \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Locked and hash-checked: a `>=` range resolved to whatever PyPI served on
# build day, so two builds of one commit could differ (hmbi#8, phase 1).
COPY requirements.lock ./
RUN pip install --no-cache-dir --require-hashes -r requirements.lock

COPY pyproject.toml ./
RUN pip install --no-cache-dir --no-deps -e . \
    # pip is a build tool: the app never runs it, and it carries vendored copies
    # (msgpack, setuptools) that a scan flags as HIGH and nothing can update.
    && pip uninstall -y pip

COPY --from=frontend /app/web/dist ./web/dist
COPY hmbi/ ./hmbi/
COPY VERSION LICENSE THIRD-PARTY.md ./

RUN python -m compileall -q hmbi/

EXPOSE 8000

CMD ["python", "-m", "hmbi"]
