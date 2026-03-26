FROM mcr.microsoft.com/playwright/python:v1.40.0-jammy

WORKDIR /app

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Install Playwright browsers (Chromium only)
RUN playwright install chromium

COPY src/ ./src/

# Create data directories
RUN mkdir -p /app/data/sessions

EXPOSE 8000

CMD ["python", "src/main.py"]
