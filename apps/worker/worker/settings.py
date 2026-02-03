from pydantic import BaseModel
from dotenv import load_dotenv
import os

load_dotenv()


class Settings(BaseModel):
    env: str = os.getenv("ENV", "dev")
    database_url: str = os.getenv(
        "DATABASE_URL",
        "postgresql+psycopg2://direct:direct@localhost:5432/direct_ai",
    )
    telegram_bot_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    telegram_chat_id: str = os.getenv("TELEGRAM_CHAT_ID", "")
    seed_scope_level: str = os.getenv("SEED_SCOPE_LEVEL", "campaign")
    seed_scope_id: int = int(os.getenv("SEED_SCOPE_ID", "123"))


settings = Settings()
