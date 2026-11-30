"""Entry point for uvicorn:  uvicorn app.server:app --port 8000"""

from riq_pipeline.logjson import setup_logging

from app.main import create_app

setup_logging("gateway-api")
app = create_app()
