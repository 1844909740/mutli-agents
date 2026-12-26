import logging

from fastapi import FastAPI

from fastapi.middleware.cors import CORSMiddleware

from app.api.datarag_api import router as datarag_router

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"]
)

# DataRAG knowledge-base analysis endpoints
app.include_router(datarag_router)

# Legacy P2P endpoints depend on MySQL / LLM configuration. Keep them optional so
# the DataRAG analysis endpoints also work in a standalone checkout.
try:
    from app.api import api as legacy_api

    app.include_router(legacy_api.app, prefix="")
except Exception as exc:  # pragma: no cover - depends on local deployment config
    logging.warning("Legacy P2P API not loaded: %s", exc)


@app.get("/")
async def root():
    return {"message": "Hello World"}


@app.get("/hello/{name}")
async def say_hello(name: str):
    return {"message": f"Hello {name}"}
