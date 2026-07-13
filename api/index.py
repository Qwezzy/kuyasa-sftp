"""
Vercel serverless entry point for the Kuyasa SFTP Transfer Service.

All HTTP traffic is rewritten to this handler; FastAPI serves the API and
the built React dashboard from app/static/.
"""

from app.main import app  # noqa: F401