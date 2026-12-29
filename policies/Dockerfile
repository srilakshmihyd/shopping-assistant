# Loads the dispute rules into the database (backend/policies.py). It runs once after every push.
# Build it from the main folder:   docker build -f policies/Dockerfile .
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt langchain-text-splitters==1.2.0 pypdfium2==5.16.1 pillow==13.0.0
COPY backend/*.py ./
COPY policies/catalog.json policies/*.pdf ./policies/
RUN useradd app
USER app
ENV PYTHONUNBUFFERED=1
CMD ["python", "policies.py", "policies"]
