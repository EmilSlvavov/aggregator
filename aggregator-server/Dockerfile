# One image, two roles: "api" (FastAPI) and "worker" (runs Claude Code jobs).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    # Claude Code is updated by rebuilding the image (./update.sh), not in place.
    DISABLE_AUTOUPDATER=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends curl ca-certificates bash \
 && rm -rf /var/lib/apt/lists/*

# Never run as root inside the container. /data is the app-data volume (encryption key,
# embedding model); owning it here means a fresh Docker volume is created writable for "app".
RUN useradd --create-home --uid 1000 app \
 && mkdir -p /data \
 && chown app:app /data
USER app
WORKDIR /home/app
ENV PATH="/home/app/.local/bin:${PATH}"

# Official native installer, stable channel.
RUN curl -fsSL https://claude.ai/install.sh | bash -s stable \
 && claude --version

COPY --chown=app:app requirements.txt .
RUN pip install --user --no-cache-dir -r requirements.txt

COPY --chown=app:app app ./app

# Empty working dir for Claude runs, so no CLAUDE.md / project settings are picked up.
RUN mkdir -p /home/app/claude-sandbox

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
