FROM python:3.12-slim
WORKDIR /app
COPY db.py server.py index.html manifest.json ./
COPY vendor/ ./vendor/
EXPOSE 8080
CMD ["python", "server.py"]
