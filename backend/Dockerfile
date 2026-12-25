# Start from a small Linux that already has Python
FROM python:3.12-slim
WORKDIR /app

# Libraries first: Docker reuses this step when only our code changes
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Then our code
COPY *.py ./

# Run as a normal user, not as administrator
RUN useradd app && chown app /app
USER app

# Show log messages immediately
ENV PYTHONUNBUFFERED=1

# 0.0.0.0 means "accept visitors from outside this container".
# The worker uses this same image, but starts with: python worker.py
EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
