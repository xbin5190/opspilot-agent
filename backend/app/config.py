from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = PROJECT_ROOT / ".env"


class Settings(BaseSettings):
    """全局配置，自动从项目根目录 .env 加载（严禁打印密钥字段）。"""

    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # 1. 快速/低成本模型层
    fast_llm_base_url: str = "https://api.deepseek.com/v1"
    fast_llm_api_key: str = ""
    fast_llm_model: str = "deepseek-flash"

    # 2. 强推理/兜底模型层
    strong_llm_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/"
    strong_llm_api_key: str = ""
    strong_llm_model: str = "gemini-2.5-flash"

    # 3. Embedding 与 Rerank 层
    embedding_provider: str = "local"
    embedding_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/"
    embedding_api_key: str = ""
    embedding_model: str = "text-embedding-004"
    enable_rerank: bool = True

    # 4. 数据库与 Redis 配置（v1 默认 SQLite；v2 支持一键切 PostgreSQL + pgvector + Redis）
    database_url: str = "sqlite+aiosqlite:///./opspilot.db"
    redis_url: str = ""

    # 5. 安全、记忆压缩与成本保护
    high_risk_refund_threshold: float = 200.0
    daily_token_budget: int = 500000
    conversation_window_turns: int = 4

    # 6. 外部安全代码执行沙箱 MCP（aegis-sandbox 双项目联动）
    aegis_mcp_url: str = "http://127.0.0.1:8090/mcp"
    aegis_timeout_sec: float = 25.0

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith("postgresql")

    @property
    def resolved_database_url(self) -> str:
        """将相对路径 SQLite URL 稳定锚定到项目根目录；PostgreSQL URL 原样返回。"""
        prefix = "sqlite+aiosqlite:///./"
        if self.database_url.startswith(prefix):
            rel_path = self.database_url[len(prefix) :]
            abs_path = (PROJECT_ROOT / rel_path).resolve()
            return f"sqlite+aiosqlite:///{abs_path.as_posix()}"
        return self.database_url

    @property
    def psycopg_dsn(self) -> str:
        """供 psycopg_pool / LangGraph AsyncPostgresSaver 使用的标准 postgresql:// DSN。"""
        url = self.database_url
        if url.startswith("postgresql+asyncpg://"):
            return "postgresql://" + url[len("postgresql+asyncpg://") :]
        if url.startswith("postgresql+psycopg://"):
            return "postgresql://" + url[len("postgresql+psycopg://") :]
        return url

    @property
    def kb_dir(self) -> Path:
        return PROJECT_ROOT / "data" / "kb"


settings = Settings()
