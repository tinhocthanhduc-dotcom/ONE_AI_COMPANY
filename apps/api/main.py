import os

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

app = FastAPI()


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/health/ready")
def ready():
    engine = None
    try:
        engine = create_engine(os.environ["DATABASE_URL"], connect_args={"connect_timeout": 3})
        with engine.connect() as connection:
            role = connection.execute(text("SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")).one()
            if role != ("one_app", False, False):
                raise ValueError("unexpected database role")
            connection.execute(text("SELECT 1"))
        return {"status": "ok"}
    except (SQLAlchemyError, KeyError, ValueError):
        return JSONResponse(status_code=503, content={"status": "unavailable"})
    finally:
        if engine is not None:
            engine.dispose()
