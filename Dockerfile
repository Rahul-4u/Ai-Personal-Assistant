FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir \
    fastapi uvicorn[standard] python-dotenv python-multipart \
    google-genai edge-tts requests pillow websockets

COPY . .

ENV HOST=0.0.0.0
ENV PORT=8000
ENV ENABLE_LOCAL_FALLBACK=false

EXPOSE 8000

CMD ["sh", "-c", "uvicorn server:app --host 0.0.0.0 --port ${PORT:-8000}"]
