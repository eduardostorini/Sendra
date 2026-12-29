FROM node:22-alpine AS frontend
WORKDIR /build
ENV NODE_ENV=production
COPY package*.json ./
RUN npm install
COPY app/static ./app/static
RUN npm install --no-save chart.js@4.4.9 tailwindcss@3.4.17
COPY app/templates/status.html ./status.html
RUN npx tailwindcss -i ./app/static/css/send-status.css -o /build/status.min.css --content ./status.html --minify

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN addgroup --system sendra && adduser --system --ingroup sendra sendra
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
COPY --from=frontend /build/status.min.css ./app/static/css/status.min.css
COPY --from=frontend /build/node_modules/chart.js/dist/chart.umd.js ./app/static/js/chart.umd.js
RUN chmod +x /app/docker/entrypoint.sh && mkdir -p /app/uploads && chown sendra:sendra /app/uploads
USER sendra
EXPOSE 17483
ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["gunicorn", "--bind", "0.0.0.0:17483", "--workers", "2", "--threads", "4", "--timeout", "120", "wsgi:app"]

