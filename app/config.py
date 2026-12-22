from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings read from environment variables or a local .env file."""

    app_name: str = "ServicePulse API"
    debug: bool = False
    database_url: str = "postgresql+asyncpg://servicepulse:servicepulse@localhost:5432/servicepulse"
    redis_url: str = "redis://localhost:6379/0"
    jwt_secret: str = "local-development-secret-change-before-deployment"
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 60
    github_client_id: str = ""
    github_client_secret: str = ""
    github_redirect_uri: str = "http://localhost:8000/api/v1/auth/github/callback"
    frontend_url: str = "http://localhost:8000"
    smtp_host: str = "localhost"
    smtp_port: int = 1025
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = "servicepulse@localhost"
    smtp_starttls: bool = False
    login_rate_limit_per_email: int = 5
    login_rate_limit_per_ip: int = 20
    login_rate_limit_window_seconds: int = 900
    trust_proxy_headers: bool = False

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
