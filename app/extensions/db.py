"""Database extension facade matching `app/extensions/db.py` helpers."""
from sqlalchemy import text
from app import db


def get_db_connection():
    return db.engine.connect()


def query(sql: str, params: dict | None = None):
    with db.engine.connect() as conn:
        result = conn.execute(text(sql), params or {})
        return [dict(row._mapping) for row in result]


def execute(sql: str, params: dict | None = None):
    with db.engine.begin() as conn:
        res = conn.execute(text(sql), params or {})
        return res.rowcount
