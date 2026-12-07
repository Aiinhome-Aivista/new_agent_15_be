"""Azure Database for MySQL provider supporting AZURE_DB_* env keys."""
import os
from urllib.parse import quote_plus
from app.services.db.base import BaseDBProvider


class AzureDBProvider(BaseDBProvider):
    provider_name = "AZURE"

    def build_uri(self) -> str:
        driver = (os.getenv("AZURE_DB_DRIVER") or "mysql+pymysql").strip()
        host = (
            os.getenv("AZURE_DB_HOST")
            or os.getenv("DB_HOST")
            or os.getenv("MYSQL_HOST")
            or "localhost"
        ).strip()
        port = (
            os.getenv("AZURE_DB_PORT")
            or os.getenv("DB_PORT")
            or "3306"
        ).strip()
        user = (
            os.getenv("AZURE_DB_USER")
            or os.getenv("DB_USER")
            or "root"
        ).strip()
        password = os.getenv("AZURE_DB_PASSWORD")
        if not password:
            password = os.getenv("DB_PASSWORD", "")
        database = (
            os.getenv("AZURE_DB_DATABASE")
            or os.getenv("AZURE_DB_NAME")
            or os.getenv("DB_NAME")
            or "devaa_db"
        ).strip()

        safe_pw = quote_plus(password) if password else ""
        uri = f"{driver}://{user}:{safe_pw}@{host}:{port}/{database}"
        ssl_mode = (os.getenv("AZURE_DB_SSL_MODE") or "").strip()
        if ssl_mode and "pymysql" not in driver:
            uri += f"?sslmode={ssl_mode}"
        return uri
