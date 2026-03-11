FROM python:3.11-slim

# Non-root user
RUN useradd --create-home --shell /bin/bash botuser

WORKDIR /app

# Install dependencies first (better layer caching)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy source code
COPY . .

# Remove any local .env that might have been copied
RUN rm -f .env

# Ownership
RUN chown -R botuser:botuser /app

USER botuser

CMD ["python", "main.py"]
