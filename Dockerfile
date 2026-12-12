FROM python:3.12-slim

# Run as an unprivileged user (UID 1000). The app writes its SQLite DB, reports and regression cases
# under /app, so everything there is owned by that user.
RUN useradd -m -u 1000 user
USER user
ENV HOME=/home/user PATH=/home/user/.local/bin:$PATH PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

COPY --chown=user requirements.txt .
RUN pip install --user -r requirements.txt
COPY --chown=user . .

# DB_PATH defaults to /app/arka.db (container disk). On a fresh container, bootstrap creates the schema and
# seeds synthetic demo history; set DB_PATH to a mounted volume where one exists to keep data across restarts.
# Render (and most hosts) inject PORT; 8000 is the local default.
ENV PORT=8000
EXPOSE 8000
# exec hands PID 1 to uvicorn so it receives SIGTERM from the platform and shuts down cleanly.
CMD ["sh", "-c", "python -m scripts.bootstrap && exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --workers 1"]
