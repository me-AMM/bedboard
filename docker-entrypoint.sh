#!/bin/sh
# Wait for the database, create tables, load seed data if empty, then start the app.
set -e
python seed.py
exec "$@"
