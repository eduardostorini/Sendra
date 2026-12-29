FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY upstream/scripts/scrape.py .
COPY *.py alembic.ini ./
COPY migrations migrations
COPY templates templates
COPY static static
ENV PYTHONUNBUFFERED=1
CMD ["sh","-c","alembic upgrade head && exec gunicorn -b 0.0.0.0:$APP_PORT -w 2 --threads 12 app:app"]
