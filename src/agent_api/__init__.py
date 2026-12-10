"""agent-api: a ProfileLens backend that answers questions about a profile with an LLM."""


def main() -> None:
    """Runs the API with uvicorn on 0.0.0.0:$PORT (default 8080)."""
    import logging

    import uvicorn

    from .app import create_app
    from .settings import Settings

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = Settings()
    uvicorn.run(
        create_app(settings),
        host="0.0.0.0",
        port=settings.port,
        proxy_headers=True,
        forwarded_allow_ips="*",
        access_log=False,  # AccessLogMiddleware logs without query strings
    )
