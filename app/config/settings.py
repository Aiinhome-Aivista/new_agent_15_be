import os
from urllib.parse import quote_plus
from dotenv import load_dotenv

load_dotenv()


def _env_bool(key: str, default: bool = False) -> bool:
    raw = os.getenv(key)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_int(key: str, default: int) -> int:
    raw = os.getenv(key)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _build_database_uri(
    db_provider: str,
    db_user: str,
    db_password: str,
    db_host: str,
    db_port: str,
    db_name: str,
) -> str:
    """Resolve SQLAlchemy database URI via DBFactory (explicit DATABASE_URL wins)."""
    explicit_url = os.getenv("DATABASE_URL", "").strip()
    if explicit_url:
        return explicit_url

    provider = (db_provider or "DEFAULT").strip().upper()
    if provider == "DEFAULT":
        env_host = os.getenv("DB_HOST") or os.getenv("MYSQL_HOST")
        if env_host is None and db_host:
            safe_pw = quote_plus(db_password) if db_password else ""
            return f"mysql+pymysql://{db_user}:{safe_pw}@{db_host}:{db_port}/{db_name}"

    from app.services.db.factory import DBFactory
    return DBFactory.get_provider(provider).build_uri()


class Config:
    # ── 1. Application / Server ──────────────────────────────────
    APP_NAME = os.getenv("APP_NAME") or os.getenv("PROJECT_NAME", "DEVAA")
    PROJECT_NAME = os.getenv("PROJECT_NAME") or APP_NAME
    APP_ENV = os.getenv("APP_ENV") or os.getenv("FLASK_ENV", "development")
    FLASK_ENV = os.getenv("FLASK_ENV") or APP_ENV
    FLASK_DEBUG = _env_bool("FLASK_DEBUG", False)
    HOST = os.getenv("HOST", "0.0.0.0")
    PORT = _env_int("PORT", 3050)
    API_PREFIX = os.getenv("API_PREFIX", "/api")
    ALLOWED_ORIGINS = [
        o.strip() for o in os.getenv("ALLOWED_ORIGINS", "http://localhost:5173").split(",") if o.strip()
    ]

    # ── 2. Database Options ──────────────────────────────────────
    DB_PROVIDER = os.getenv("DB_PROVIDER", "DEFAULT").strip().upper()
    DB_USER = os.getenv("DB_USER") or os.getenv("MYSQL_USER", "root")
    DB_PASSWORD = os.getenv("DB_PASSWORD") if os.getenv("DB_PASSWORD") is not None else os.getenv("MYSQL_PASSWORD", "")
    DB_HOST = os.getenv("DB_HOST") or os.getenv("MYSQL_HOST", "localhost")
    DB_PORT = os.getenv("DB_PORT") or os.getenv("MYSQL_PORT", "3306")
    DB_NAME = os.getenv("DB_NAME") or os.getenv("MYSQL_DATABASE", "devaa_db")

    AWS_DB_DRIVER = os.getenv("AWS_DB_DRIVER", "mysql+pymysql")
    AWS_DB_HOST = os.getenv("AWS_RDS_HOST") or os.getenv("AWS_DB_HOST", "")
    AWS_DB_PORT = os.getenv("AWS_RDS_PORT") or os.getenv("AWS_DB_PORT", "3306")
    AWS_DB_USER = os.getenv("AWS_RDS_USER") or os.getenv("AWS_DB_USER", "")
    AWS_DB_PASSWORD = os.getenv("AWS_RDS_PASSWORD") or os.getenv("AWS_DB_PASSWORD", "")
    AWS_DB_NAME = os.getenv("AWS_RDS_DATABASE") or os.getenv("AWS_DB_NAME", "")

    AZURE_DB_DRIVER = os.getenv("AZURE_DB_DRIVER", "mysql+pymysql")
    AZURE_DB_HOST = os.getenv("AZURE_DB_HOST", "")
    AZURE_DB_PORT = os.getenv("AZURE_DB_PORT", "3306")
    AZURE_DB_USER = os.getenv("AZURE_DB_USER", "")
    AZURE_DB_PASSWORD = os.getenv("AZURE_DB_PASSWORD", "")
    AZURE_DB_NAME = os.getenv("AZURE_DB_DATABASE") or os.getenv("AZURE_DB_NAME", "")
    AZURE_DB_SSL_MODE = os.getenv("AZURE_DB_SSL_MODE", "")

    SQLALCHEMY_DATABASE_URI = _build_database_uri(
        DB_PROVIDER, DB_USER, DB_PASSWORD, DB_HOST, DB_PORT, DB_NAME
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = (
        {}
        if SQLALCHEMY_DATABASE_URI.startswith("sqlite:")
        else {
            "pool_recycle": 280,
            "pool_pre_ping": True,
        }
    )

    # ── 3. LLM Models ────────────────────────────────────────────
    LLM_PROVIDER = os.getenv("LLM_PROVIDER", "gemini")

    GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
    GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite")
    GEMINI_DEVELOPER_MODEL = os.getenv("GEMINI_DEVELOPER_MODEL", "")
    GEMINI_VALIDATOR_MODEL = os.getenv("GEMINI_VALIDATOR_MODEL", "")

    GEMINI_API_KEY_1 = os.getenv("GEMINI_API_KEY_1")
    GEMINI_API_KEY_2 = os.getenv("GEMINI_API_KEY_2")
    GEMINI_API_KEY_3 = os.getenv("GEMINI_API_KEY_3")
    GEMINI_API_KEY_4 = os.getenv("GEMINI_API_KEY_4")
    GEMINI_API_KEY_5 = os.getenv("GEMINI_API_KEY_5")

    GEMINI_AGENT_KEY_MAP = {
        "IntakeValidation": "GEMINI_API_KEY_1",
        "RepoAnalysis":     "GEMINI_API_KEY_2",
        "Developer":        "GEMINI_API_KEY_3",
        "Validator":        "GEMINI_API_KEY_4",
        "BranchPR":         "GEMINI_API_KEY_5",
        "Comment":          "GEMINI_API_KEY_5",
        "ReworkHandler":    "GEMINI_API_KEY_1",
    }

    OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
    OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
    OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL")

    ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")
    ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-3-5-sonnet-20241022")

    AZURE_OPENAI_API_KEY = os.getenv("AZURE_OPENAI_API_KEY")
    AZURE_OPENAI_ENDPOINT = os.getenv("AZURE_OPENAI_ENDPOINT")
    AZURE_OPENAI_DEPLOYMENT = os.getenv("AZURE_OPENAI_DEPLOYMENT", "gpt-4o")
    AZURE_OPENAI_API_VERSION = os.getenv("AZURE_OPENAI_API_VERSION", "2024-02-01")

    LLM_API_URL = os.getenv("LLM_API_URL")
    LLM_MODEL = os.getenv("LLM_MODEL")
    LLM_TIMEOUT = _env_int("LLM_TIMEOUT", 300)

    # ── 4. Chunking Models / Strategy ────────────────────────────
    ENABLE_LLM_CHUNKING = _env_bool("ENABLE_LLM_CHUNKING", False)
    CHUNKING_API_URL = os.getenv("CHUNKING_API_URL", "")
    CHUNKING_MODEL = os.getenv("CHUNKING_MODEL", "qwen2.5:1.5b")
    CHUNKING_TIMEOUT = _env_int("CHUNKING_TIMEOUT", 60)

    # ── 5. Embedding Models ──────────────────────────────────────
    EMBEDDING_PROVIDER = os.getenv("EMBEDDING_PROVIDER", "huggingface").strip().lower()
    EMBEDDING_MODEL_NAME = os.getenv("EMBEDDING_MODEL_NAME", "all-MiniLM-L6-v2")
    EMBEDDING_MODEL_VERSION = os.getenv("EMBEDDING_MODEL_VERSION", "v1.0")
    OLLAMA_EMBEDDING_MODEL = os.getenv("OLLAMA_EMBEDDING_MODEL", "nomic-embed-text")
    OLLAMA_EMBEDDING_URL = os.getenv("OLLAMA_EMBEDDING_URL", "")
    GEMINI_EMBEDDING_API_KEY = os.getenv("GEMINI_EMBEDDING_API_KEY", "")
    GEMINI_EMBEDDING_MODEL = os.getenv("GEMINI_EMBEDDING_MODEL", "gemini-embedding-001")
    OPENAI_EMBEDDING_API_KEY = os.getenv("OPENAI_EMBEDDING_API_KEY", "")
    OPENAI_EMBEDDING_MODEL = os.getenv("OPENAI_EMBEDDING_MODEL", "text-embedding-3-small")

    # ── 6. Reranking Models ──────────────────────────────────────
    ENABLE_RERANKER = _env_bool("ENABLE_RERANKER", False)
    RERANKER_MODEL = os.getenv("RERANKER_MODEL", "BAAI/bge-reranker-base")
    RERANK_TOP_K = _env_int("RERANK_TOP_K", 6)

    # ── 7. Vector Database Options ───────────────────────────────
    VECTOR_DB_PROVIDER = os.getenv("VECTOR_DB_PROVIDER", "DEFAULT").strip().upper()
    CHROMA_PERSIST_DIR = (
        os.getenv("CHROMA_PERSIST_DIR")
        or os.getenv("CHROMA_PATH")
        or os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "chroma_db"))
    )
    CHROMA_PATH = os.getenv("CHROMA_PATH") or CHROMA_PERSIST_DIR
    RAG_CHUNK_SIZE = _env_int("RAG_CHUNK_SIZE", 800)
    RAG_CHUNK_OVERLAP = _env_int("RAG_CHUNK_OVERLAP", 120)
    RAG_TOP_K = _env_int("RAG_TOP_K", 6)
    RAG_USE_RRF = _env_bool("RAG_USE_RRF", False)
    RAG_RRF_K = _env_int("RAG_RRF_K", 60)

    AWS_OPENSEARCH_ENDPOINT = os.getenv("AWS_OPENSEARCH_ENDPOINT", "")
    AWS_OPENSEARCH_INDEX_NAME = os.getenv("AWS_OPENSEARCH_INDEX_NAME", "devaa-rag-index")
    AWS_OPENSEARCH_SERVICE = os.getenv("AWS_OPENSEARCH_SERVICE", "es")
    AWS_CHROMA_S3_FOLDER = os.getenv("AWS_CHROMA_S3_FOLDER", "chroma_db")

    AZURE_SEARCH_ENDPOINT = os.getenv("AZURE_SEARCH_ENDPOINT", "")
    AZURE_SEARCH_API_KEY = os.getenv("AZURE_SEARCH_API_KEY", "")
    AZURE_SEARCH_INDEX_NAME = os.getenv("AZURE_SEARCH_INDEX_NAME", "devaa-rag-index")
    AZURE_SEARCH_API_VERSION = os.getenv("AZURE_SEARCH_API_VERSION", "2024-07-01")

    # ── 8. Storage Configuration ─────────────────────────────────
    CLOUD_PROVIDER = os.getenv("CLOUD_PROVIDER", "DEFAULT").strip().upper()
    UPLOAD_PATH = os.getenv("UPLOAD_PATH", "./data/uploads")
    WORKSPACES_DIR = os.getenv(
        "WORKSPACES_DIR",
        os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "workspaces")),
    )
    AWS_ACCESS_KEY_ID = os.getenv("AWS_ACCESS_KEY_ID", "")
    AWS_SECRET_ACCESS_KEY = os.getenv("AWS_SECRET_ACCESS_KEY", "")
    AWS_DEFAULT_REGION = os.getenv("AWS_DEFAULT_REGION") or os.getenv("AWS_REGION", "us-east-1")
    AWS_REGION = AWS_DEFAULT_REGION
    AWS_S3_BUCKET_NAME = os.getenv("AWS_S3_BUCKET_NAME") or os.getenv("AWS_S3_BUCKET", "")
    AWS_S3_BUCKET = AWS_S3_BUCKET_NAME
    AWS_S3_BASE_FOLDER = os.getenv("AWS_S3_BASE_FOLDER", "")
    AWS_S3_AGENT_FOLDER = os.getenv("AWS_S3_AGENT_FOLDER", "")
    AZURE_STORAGE_CONNECTION_STRING = os.getenv("AZURE_STORAGE_CONNECTION_STRING", "")
    AZURE_CONTAINER_NAME = os.getenv("AZURE_CONTAINER_NAME") or os.getenv("AZURE_STORAGE_CONTAINER", "devaa-uploads")
    AZURE_STORAGE_CONTAINER = AZURE_CONTAINER_NAME

    # ── 9. Integrations, Auth, Guardrails & Observability ─────────
    SECRET_KEY = os.getenv("SECRET_KEY", "default-secret-key-change-me!!")

    ACTIVE_TASK_PROVIDER = os.getenv("ACTIVE_TASK_PROVIDER", "jira")
    MIN_SYNC_PRIORITY = os.getenv("MIN_SYNC_PRIORITY", "all")
    JIRA_BASE_URL = os.getenv("JIRA_BASE_URL", "")
    JIRA_PROJECT_KEY = os.getenv("JIRA_PROJECT_KEY", "DEVAA")
    JIRA_EMAIL = os.getenv("JIRA_EMAIL", "")
    JIRA_API_TOKEN = os.getenv("JIRA_API_TOKEN", "")
    JIRA_STATUS_TODO = os.getenv("JIRA_STATUS_TODO", "To Do")
    JIRA_STATUS_IN_PROGRESS = os.getenv("JIRA_STATUS_IN_PROGRESS", "In Progress")
    JIRA_STATUS_QA_TESTING = os.getenv("JIRA_STATUS_QA_TESTING", "QA Testing")
    JIRA_STATUS_DONE = os.getenv("JIRA_STATUS_DONE", "Done")
    SYNC_INTERVAL_MINUTES = _env_int("SYNC_INTERVAL_MINUTES", 10)

    GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
    GITHUB_BASE_URL = os.getenv("GITHUB_BASE_URL", "https://api.github.com")
    GITHUB_ORG = os.getenv("GITHUB_ORG", "")
    GITHUB_DEFAULT_BASE_BRANCH = os.getenv("GITHUB_DEFAULT_BASE_BRANCH", "main")

    GITLAB_TOKEN = os.getenv("GITLAB_TOKEN", "")
    GITLAB_BASE_URL = os.getenv("GITLAB_BASE_URL", "https://gitlab.com")

    AGENT_MAX_LOOP_ITERATIONS = _env_int("AGENT_MAX_LOOP_ITERATIONS", 3)
    ALLOWED_REPO_PREFIXES = [
        p.strip() for p in os.getenv("ALLOWED_REPO_PREFIXES", "").split(",") if p.strip()
    ]
    ENABLE_OUTPUT_SCANNING = _env_bool("ENABLE_OUTPUT_SCANNING", True)
    STRICT_VALIDATOR_GATE = _env_bool("STRICT_VALIDATOR_GATE", False)

    SMTP_HOST = os.getenv("SMTP_HOST") or os.getenv("SMTP_SERVER", "")
    SMTP_PORT = _env_int("SMTP_PORT", 587)
    SMTP_USER = os.getenv("SMTP_USER") or os.getenv("SMTP_EMAIL", "")
    SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
    SMTP_FROM_EMAIL = (
        os.getenv("SMTP_FROM_EMAIL")
        or os.getenv("SMTP_EMAIL")
        or os.getenv("SMTP_USER", "noreply@devaa.ai")
    )
    SMTP_USE_TLS = _env_bool("SMTP_USE_TLS", True)

    LANGCHAIN_TRACING_V2 = _env_bool("LANGCHAIN_TRACING_V2", False)
    LANGCHAIN_API_KEY = os.getenv("LANGCHAIN_API_KEY", "")
    LANGCHAIN_PROJECT = os.getenv("LANGCHAIN_PROJECT", "devaa")
    OTEL_ENABLED = _env_bool("OTEL_ENABLED", False)
    OTEL_EXPORTER_OTLP_ENDPOINT = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "")
    OTEL_SERVICE_NAME = os.getenv("OTEL_SERVICE_NAME", "devaa-backend")


if not (Config.LANGCHAIN_TRACING_V2 and (Config.LANGCHAIN_API_KEY or "").strip()):
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
