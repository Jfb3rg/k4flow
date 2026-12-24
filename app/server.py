"""Gunicorn entry point. Run one worker with multiple threads."""

from .web import app, connect, PASSWORD, DB
from .watch import start
from . import backups, dropfolder

if PASSWORD:
    backups.cleanup(DB)
    start(connect, DB)
    dropfolder.start(connect, DB)
