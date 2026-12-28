from pathlib import Path

import psycopg
from fastapi import FastAPI, HTTPException

app = FastAPI(title="XINGXV", docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/api/v1/health")
def health() -> dict[str, str]:
    """Readiness includes the database, vector extension and initial space."""
    try:
        with psycopg.connect(
            host="db",
            dbname="xingxv",
            user="xingxv_api",
            password=Path("/client/password").read_text().strip(),
            connect_timeout=2,
            options="-c statement_timeout=1500",
        ) as db:
            ready = db.execute(
                "SELECT 1 FROM spaces WHERE space_id = 'campus' "
                "AND EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')"
            ).fetchone()
    except (OSError, psycopg.Error):
        ready = None
    if not ready:
        raise HTTPException(status_code=503, detail="not_ready")
    return {"status": "ok"}
