from fastapi import FastAPI, HTTPException
from sqlalchemy import text

from personal_assistant.db.session import SessionFactory

app = FastAPI(
    title="Personal Assistant API",
    version="0.1.0",
    description="Health and operational endpoints for the personal assistant.",
)


@app.get("/health", tags=["operations"])
async def health() -> dict[str, str]:
    try:
        async with SessionFactory() as session:
            await session.execute(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Database unavailable") from exc
    return {"status": "ok"}
