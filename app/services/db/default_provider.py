"""Default / Local MySQL provider supporting both DB_* and MYSQL_* env aliases."""
import os
from urllib.parse import quote_plus
from app.services.db.base import BaseDBProvider


class DefaultDBProvider(BaseDBProvider):
    provider_name = "DEFAULT"

    def build_uri(self) -> str:
        host = os.getenv("DB_HOST") or os.getenv("MYSQL_HOST") or "localhost"
        port = os.getenv("DB_PORT") or os.getenv("MYSQL_PORT") or "3306"
        user = os.getenv("DB_USER") or os.getenv("MYSQL_USER") or "root"
        password = os.getenv("DB_PASSWORD")
        if password is None:
            password = os.getenv("MYSQL_PASSWORD", "")
        database = os.getenv("DB_NAME") or os.getenv("MYSQL_DATABASE") or "devaa_db"

        safe_pw = quote_plus(password) if password else ""
        return f"mysql+pymysql://{user}:{safe_pw}@{host}:{port}/{database}"
