# Portable image for any container host (Railway, Fly.io, Hugging Face Spaces, Cloud Run).
FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
COPY config config
COPY data/nri_snapshot.json data/nri_snapshot.json
COPY web web
ENV PORT=8000
EXPOSE 8000
# GEMINI_API_KEY comes from the host's secret settings, not the image
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]
