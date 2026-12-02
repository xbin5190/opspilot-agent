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

    # 3. Embedding 层（默认 local 零费用，可切换 openai_compatible）
    embedding_provider: str = "local"
    embedding_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/"
    embedding_api_key: str = ""
    embedding_model: str = "text-embedding-004"

    # 4. 数据库配置
    database_url: str = "sqlite+aiosqlite:///./opspilot.db"

    # 5. 安全与成本保护
    high_risk_refund_threshold: float = 200.0
    daily_token_budget: int = 500000

    @property
    def resolved_database_url(self) -> str:
        """将相对路径 SQLite URL 稳定锚定到项目根目录，避免因启动目录不同生成多个库文件。"""
        prefix = "sqlite+aiosqlite:///./"
        if self.database_url.startswith(prefix):
            rel_path = self.database_url[len(prefix) :]
            abs_path = (PROJECT_ROOT / rel_path).resolve()
            return f"sqlite+aiosqlite:///{abs_path.as_posix()}"
        return self.database_url

    @property
    def kb_dir(self) -> Path:
        return PROJECT_ROOT / "data" / "kb"


settings = Settings()
