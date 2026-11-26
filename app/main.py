# app/main.py
from fastapi import FastAPI

app = FastAPI(title="LAN Print Service")


@app.get("/api/health")
async def health() -> dict[str, str]:
    """健康检查。"""
    return {"status": "ok"}
