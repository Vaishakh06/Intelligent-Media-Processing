FROM python:3.9-slim

WORKDIR /app

# Install system dependencies including Tesseract OCR and libmagic
RUN apt-get update && apt-get install -y \
    tesseract-ocr \
    libtesseract-dev \
    libmagic1 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

COPY start.sh .
RUN chmod +x start.sh

# Expose API port
EXPOSE 8000

# Production entrypoint: runs FastAPI + RQ worker together
CMD ["./start.sh"]
