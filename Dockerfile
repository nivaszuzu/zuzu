FROM python:3.12-slim
WORKDIR /app
COPY db.py server.py index.html manifest.json ./
EXPOSE 8080
CMD ["python", "server.py"]
