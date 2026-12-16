# Bed Board app image: same image for Stages 2, 3 and 4.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Dependencies first, so code changes don't reinstall them
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py seed.py docker-entrypoint.sh ./
COPY templates ./templates

# Run as a non-root user
RUN useradd --create-home --uid 10001 bedboard \
    && chmod +x docker-entrypoint.sh
USER 10001

EXPOSE 5000
ENTRYPOINT ["./docker-entrypoint.sh"]
CMD ["gunicorn", "--workers", "2", "--bind", "0.0.0.0:5000", "app:app"]
