FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY . .
# DB lives on a mounted volume in production (DB_PATH=/data/arka.db); falls back to the image dir.
ENV PORT=8000
EXPOSE 8000
CMD python -m scripts.bootstrap && uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --workers 1
