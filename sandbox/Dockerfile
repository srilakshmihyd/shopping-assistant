# The locked box that opens uploaded files. OpenShell starts a new one for every upload.
FROM python:3.12-slim

# The malware scanner and the text reader
RUN apt-get update \
    && apt-get install -y --no-install-recommends clamav clamav-freshclam tesseract-ocr \
    && rm -rf /var/lib/apt/lists/*

# The list of known malware. The box has no internet, so the list comes with the image:
# build the image again regularly, or the scanner won't know new malware.
RUN freshclam

RUN pip install --no-cache-dir pillow==13.0.0 pypdfium2==5.16.1

WORKDIR /app
COPY check_file.py .

# Run as a normal user, not as administrator
RUN useradd --create-home sandbox
USER sandbox
