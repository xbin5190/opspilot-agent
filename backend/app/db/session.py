from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import settings


class Base(DeclarativeBase):
    """SQLAlchemy 2.0 声明式基类。"""


engine_kwargs: dict = {"echo": False, "future": True}
if settings.is_postgres:
    engine_kwargs.update(
        {
            "pool_size": 15,
            "max_overflow": 25,
            "pool_pre_ping": True,
        }
    )

engine = create_async_engine(settings.resolved_database_url, **engine_kwargs)

AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def get_db_session():
    async with AsyncSessionLocal() as session:
        yield session
