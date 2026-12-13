FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    DB_PATH=/app/state/bot.db DASHBOARD_HOST=0.0.0.0 DASHBOARD_PORT=8080

WORKDIR /app
COPY requirements.txt constraints.txt ./
RUN pip install --no-cache-dir -r requirements.txt -c constraints.txt

COPY bot ./bot
COPY dashboard ./dashboard
COPY run.py launch.py start.sh requirements.txt constraints.txt CHANGELOG.md ./

# Dashboard updates go to /app/state/releases (the volume), never over these files.
RUN useradd --create-home --uid 1000 bot && mkdir -p /app/state && chown bot /app/state
USER bot

EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=10s --start-period=30s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=5)"

CMD ["sh", "start.sh"]
