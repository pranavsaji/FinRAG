# src/finrag/config.py
from pydantic_settings import BaseSettings
from pydantic import Field

class Settings(BaseSettings):
    # Neo4j
    neo4j_uri: str = Field("bolt://localhost:7687", env="NEO4J_URI")
    neo4j_user: str = Field("neo4j", env="NEO4J_USER")
    neo4j_password: str = Field("testpassword", env="NEO4J_PASSWORD")

    # LLM
    openai_api_key: str | None = Field(None, env="OPENAI_API_KEY")
    groq_api_key: str | None = Field(None, env="GROQ_API_KEY")
    groq_base_url: str = Field("https://api.groq.com/openai/v1", env="GROQ_BASE_URL")

    # Parsing defaults
    tables_out: str = Field("./tables_out", env="TABLES_OUT")

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"

settings = Settings()
