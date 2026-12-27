FROM node:22-alpine AS frontend
WORKDIR /build
COPY package*.json ./
RUN npm install
COPY app/static ./app/static

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN addgroup --system sendra && adduser --system --ingroup sendra sendra
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN chmod +x /app/docker/entrypoint.sh && chown -R sendra:sendra /app
USER sendra
EXPOSE 17483
ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["gunicorn", "--bind", "0.0.0.0:17483", "--workers", "2", "--threads", "4", "--timeout", "120", "wsgi:app"]

