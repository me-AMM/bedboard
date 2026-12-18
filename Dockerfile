# Bed Board app image: same image for Stages 2, 3 and 4.
# Pinned by digest, so a rebuild starts from the same base image.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Dependencies first, so code changes don't reinstall them
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py seed.py docker-entrypoint.sh ./
COPY templates ./templates
COPY static ./static

# Run as a non-root user
# Files copied from a Windows PC can arrive as owner-only (700/600): make the app's files
# readable for the non-root user, whatever the host permissions were.
RUN useradd --create-home --uid 10001 bedboard \
    && chmod +x docker-entrypoint.sh \
    && chmod -R a+rX /app/static /app/templates
USER 10001

EXPOSE 5000
ENTRYPOINT ["./docker-entrypoint.sh"]
CMD ["gunicorn", "--workers", "2", "--bind", "0.0.0.0:5000", "app:app"]
