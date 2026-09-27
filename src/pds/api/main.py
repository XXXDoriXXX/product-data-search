import uvicorn
from fastapi import FastAPI

from pds.config import get_settings
from pds.observability import configure_logging


def create_app() -> FastAPI:
    app = FastAPI(title="Product Data Search", version="0.1.0")

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app


def run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    uvicorn.run(create_app(), host=settings.api_host, port=settings.api_port, log_config=None)
