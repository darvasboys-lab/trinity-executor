"""Loopback-only service foundation; no broker or account operations."""
from fastapi import FastAPI
from . import __version__

app = FastAPI(title="Trinity Executor", version=__version__, docs_url=None,
              redoc_url=None, openapi_url=None)

@app.get("/healthz")
def health() -> dict[str, str]:
    return {"service": "trinity-executor", "version": __version__, "status": "ok", "phase": "01"}
