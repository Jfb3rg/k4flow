"""Gunicorn entry point. Run one worker with multiple threads."""

from .web import app, connect, PASSWORD, DB
from .watch import start

if PASSWORD:
    start(connect, DB)
