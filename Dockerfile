FROM python:3.12-slim

WORKDIR /app

RUN pip install --no-cache-dir \
    fastapi uvicorn[standard] python-dotenv python-multipart \
    google-genai edge-tts requests pillow websockets

COPY . .

# Ensure writable directories for non-root containers (e.g. Hugging Face Spaces)
RUN mkdir -p /app/temp_uploads /app/created_sites /app/elementor_templates \
    && chmod -R 777 /app

ENV HOST=0.0.0.0
ENV PORT=7860
ENV ENABLE_LOCAL_FALLBACK=false

EXPOSE 7860

CMD ["sh", "-c", "uvicorn server:app --host 0.0.0.0 --port ${PORT:-7860}"]
