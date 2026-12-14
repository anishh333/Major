"""
HYBO-CityInsideOut: Central Configuration Module
Loads settings dynamically from environment variables (.env).
Enables changing Hugging Face and Supabase models/credentials without code changes.
"""

import os
import secrets
from pathlib import Path
from pydantic import BaseModel
from dotenv import load_dotenv

# Load .env file from project root
BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(dotenv_path=BASE_DIR / ".env")


# Reserved identities from the original local demo, including existing SQLite volumes.
DEMO_ACCOUNTS = {
    "admin": {"email": "admin@hybo.telangana.gov.in", "password": "Admin@1234"},
    "official_verified": {"email": "official.ghmc@telangana.gov.in", "password": "Official@1234"},
    "official_electricity": {"email": "official.tsspdcl@telangana.gov.in", "password": "Power@1234"},
    "official_transport": {"email": "official.transport@telangana.gov.in", "password": "Transport@1234"},
    "official_pending": {"email": "pending.engineer@telangana.gov.in", "password": "Pending@1234"},
    "citizen": {"email": "citizen.kavitha@gmail.com", "password": "Citizen@1234"},
}
DEMO_EMAILS = frozenset(account["email"] for account in DEMO_ACCOUNTS.values())
LEGACY_SIGNING_KEYS = {
    "hybo_telangana_dev_secret_key_9847192837",
    "hybo_telangana_super_secret_jwt_key_2026_change_in_production",
}


class Settings(BaseModel):
    # App Information
    APP_NAME: str = "HYBO-CityInsideOut"
    APP_VERSION: str = "1.0.0"
    APP_DESCRIPTION: str = "Telangana Urban Governance AI & Citizen Assistance Engine"
    APP_HOST: str = os.getenv("APP_HOST", "0.0.0.0")
    APP_PORT: int = int(os.getenv("APP_PORT", "7860"))
    APP_ENV: str = os.getenv("APP_ENV", "production")

    ENABLE_DEMO: bool = os.getenv("ENABLE_DEMO", "false").lower() == "true"

    @property
    def demo_enabled(self) -> bool:
        return self.ENABLE_DEMO and self.APP_ENV.strip().lower() in {"local", "development", "test"}

    # Hugging Face AI Configuration
    # Model choices can be changed via environment variables
    HF_TOKEN: str = os.getenv("HF_TOKEN", "")
    
    # Default instruction-following LLM (Qwen2.5-72B-Instruct or Llama-3.1-8B-Instruct)
    # Selected for exceptional multilingual instruction following & factual rigor
    HF_LLM_MODEL: str = os.getenv("HF_LLM_MODEL", "Qwen/Qwen2.5-72B-Instruct")
    
    # Multilingual embedding model supporting English, Telugu, Hindi, Urdu
    # Default: sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2 (384 dimensions)
    # Alternatives: BAAI/bge-m3 (1024), intfloat/multilingual-e5-base (768)
    HF_EMBEDDING_MODEL: str = os.getenv(
        "HF_EMBEDDING_MODEL", 
        "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    )
    
    # Ollama Local AI Configuration
    USE_OLLAMA: bool = os.getenv("USE_OLLAMA", "true").lower() == "true"
    OLLAMA_BASE_URL: str = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    OLLAMA_MODEL: str = os.getenv("OLLAMA_MODEL", "qwen3:8b")

    # Optional dedicated Hugging Face Inference Endpoint URL
    HF_INFERENCE_ENDPOINT: str = os.getenv("HF_INFERENCE_ENDPOINT", "")

    # Optional Google Gemini Cloud LLM Configuration
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "").strip()
    GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite-preview")
    
    # Transportation provider configuration
    ROUTE_PROVIDER_URL: str = os.getenv("ROUTE_PROVIDER_URL", "")
    TRANSPORT_DATA_PROVIDER_URL: str = os.getenv("TRANSPORT_DATA_PROVIDER_URL", "")
    FUEL_PRICE_PROVIDER_URL: str = os.getenv("FUEL_PRICE_PROVIDER_URL", "")
    OVERPASS_API_URL: str = os.getenv("OVERPASS_API_URL", "https://overpass-api.de/api/interpreter")
    EV_CHARGING_PROVIDER_URL: str = os.getenv("EV_CHARGING_PROVIDER_URL", "")
    TRAFFIC_PROVIDER_URL: str = os.getenv("TRAFFIC_PROVIDER_URL", "")
    WATER_FEED_URL: str = os.getenv("WATER_FEED_URL", "")
    POWER_FEED_URL: str = os.getenv("POWER_FEED_URL", "")
    MAPBOX_TOKEN: str = os.getenv("MAPBOX_TOKEN", "")

    # Supabase Database & Storage Configuration
    SUPABASE_URL: str = os.getenv("SUPABASE_URL", "")
    SUPABASE_ANON_KEY: str = os.getenv("SUPABASE_ANON_KEY", "")
    SUPABASE_SERVICE_ROLE_KEY: str = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
    SUPABASE_DB_URL: str = os.getenv("SUPABASE_DB_URL", "")
    SUPABASE_STORAGE_BUCKET: str = os.getenv("SUPABASE_STORAGE_BUCKET", "hybo-documents")

    # Security & Authentication
    JWT_SECRET: str = os.getenv("JWT_SECRET", "").strip()
    JWT_ALGORITHM: str = os.getenv("JWT_ALGORITHM", "HS256")
    JWT_EXPIRATION_MINUTES: int = int(os.getenv("JWT_EXPIRATION_MINUTES", "1440"))
    ENABLE_AUDIT_LOGGING: bool = os.getenv("ENABLE_AUDIT_LOGGING", "true").lower() == "true"
    CORS_ALLOWED_ORIGINS: str = os.getenv("CORS_ALLOWED_ORIGINS", "http://localhost:7860")

    # File Ingestion Limits
    MAX_FILE_SIZE_MB: int = int(os.getenv("MAX_FILE_SIZE_MB", "25"))
    ALLOWED_EXTENSIONS: set = {
        "pdf", "docx", "xlsx", "xls", "csv", "txt", "json", "py", "ipynb", "md"
    }

    # Storage paths
    STORAGE_DIR: Path = BASE_DIR / "storage"
    DATA_DIR: Path = Path(os.getenv("HYBO_DATA_DIR") or BASE_DIR / "data")

    # Vector & Retrieval Parameters
    EMBEDDING_DIM: int = 384
    CHUNK_SIZE: int = 650
    CHUNK_OVERLAP: int = 100
    SIMILARITY_THRESHOLD: float = 0.25
    TOP_K_CHUNKS: int = 5


settings = Settings()
if len(settings.JWT_SECRET.encode()) < 32 or settings.JWT_SECRET in LEGACY_SIGNING_KEYS:
    if not settings.demo_enabled:
        raise RuntimeError("Set JWT_SECRET to a randomly generated secret of at least 32 bytes.")
    settings.JWT_SECRET = secrets.token_urlsafe(48)

# Ensure local directories exist
settings.STORAGE_DIR.mkdir(parents=True, exist_ok=True)
settings.DATA_DIR.mkdir(parents=True, exist_ok=True)
