"""AWS RDS MySQL provider supporting AWS_RDS_* and AWS_DB_* env keys."""
import os
from urllib.parse import quote_plus
from app.services.db.base import BaseDBProvider


class AWSDBProvider(BaseDBProvider):
    provider_name = "AWS"

    def build_uri(self) -> str:
        driver = (os.getenv("AWS_DB_DRIVER") or "mysql+pymysql").strip()
        host = (
            os.getenv("AWS_RDS_HOST")
            or os.getenv("AWS_DB_HOST")
            or os.getenv("DB_HOST")
            or os.getenv("MYSQL_HOST")
            or "localhost"
        ).strip()
        port = (
            os.getenv("AWS_RDS_PORT")
            or os.getenv("AWS_DB_PORT")
            or os.getenv("DB_PORT")
            or "3306"
        ).strip()
        user = (
            os.getenv("AWS_RDS_USER")
            or os.getenv("AWS_DB_USER")
            or os.getenv("DB_USER")
            or "root"
        ).strip()
        password = os.getenv("AWS_RDS_PASSWORD")
        if not password:
            password = os.getenv("AWS_DB_PASSWORD") or os.getenv("DB_PASSWORD", "")
        database = (
            os.getenv("AWS_RDS_DATABASE")
            or os.getenv("AWS_DB_NAME")
            or os.getenv("DB_NAME")
            or "devaa_db"
        ).strip()

        safe_pw = quote_plus(password) if password else ""
        return f"{driver}://{user}:{safe_pw}@{host}:{port}/{database}"
