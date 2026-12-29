from dataclasses import dataclass
from datetime import date
from typing import Dict, List, Optional, Tuple

from cryptography.fernet import Fernet
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

MIN_SECRET_LENGTH = 32


def _split_list(raw: str) -> List[str]:
    """Accept either a comma separated string or a JSON style array."""
    cleaned = raw.strip().strip("[]")
    return [item.strip().strip("\"'") for item in cleaned.split(",") if item.strip()]


@dataclass(frozen=True)
class APIKey:
    name: str
    jurisdictions: Tuple[str, ...]  # empty means "not restricted by the key"
    expires: Optional[date]  # last day the key is accepted


def _parse_keys(raw: str, setting: str) -> Dict[str, APIKey]:
    """
    Parse comma separated "name:key[:JUR+JUR][:YYYY-MM-DD]" entries.
    Several keys may share a name, which is how keys are rotated.
    """
    keys: Dict[str, APIKey] = {}
    for entry in _split_list(raw):
        parts = entry.split(":")
        name, key, jurisdictions, expires = (parts + ["", "", "", ""])[:4]
        if (
            len(parts) > 4
            or not name
            or len(key) < MIN_SECRET_LENGTH
            or key.startswith("change-me")
        ):
            raise ValueError(
                f"{setting} entries must look like name:key, with a random key of "
                f"at least {MIN_SECRET_LENGTH} characters. Run scripts/init_env.sh."
            )
        keys[key] = APIKey(
            name,
            tuple(j.upper() for j in jurisdictions.split("+") if j),
            date.fromisoformat(expires) if expires else None,
        )
    return keys


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    database_url: str = (
        "postgresql+asyncpg://clarium:clarium_secret@localhost:5432/clarium"
    )
    redis_url: str = "redis://localhost:6379/0"

    environment: str = "development"
    log_level: str = "INFO"
    upload_dir: str = "./uploads"
    max_upload_size_mb: int = 10

    # Security. There are deliberately no usable defaults.
    secret_key: str = ""  # keys the audit trail HMAC
    data_encryption_keys: str = ""  # Fernet keys, newest first
    admin_api_keys: str = ""  # "name:key,name:key"
    service_api_keys: str = ""
    cors_origins: str = "http://localhost:3000,http://localhost:5173"
    trusted_proxy_hosts: str = ""  # hosts allowed to set X-Real-IP

    ocr_service_url: str = "tesseract"  # "tesseract", "mock" or an http URL

    # Exchange rates. Empty uses the fixed indicative table.
    fx_rates_url: str = ""
    fx_max_age_hours: int = 48

    kyc_score_threshold_verified: float = 0.75
    kyc_score_threshold_review: float = 0.50
    kyc_minimum_age: int = 18

    default_jurisdiction: str = "US"
    aml_amount_threshold: float = 10_000  # USD, used if a rule file has none
    aml_velocity_window_minutes: int = 60
    aml_velocity_max_transactions: int = 10
    aml_high_risk_score: float = 0.70

    webhook_max_retries: int = 3
    webhook_retry_backoff_seconds: int = 30
    webhook_timeout_seconds: int = 10
    webhook_allowed_private_hosts: str = ""

    # Sanctions screening of KYC applicants against sdn.csv and alt.csv in
    # SANCTIONS_LIST_DIR. Always required when ENVIRONMENT=production.
    sanctions_screening_enabled: bool = False
    sanctions_list_dir: str = "./sanctions"
    sanctions_max_age_hours: int = Field(72, gt=0)

    rules_dir: str = "./rules/jurisdictions"
    # None means "required when ENVIRONMENT=production".
    rules_require_approval: Optional[bool] = None

    # Require a user_id on AML checks and take the customer's KYC state into account.
    aml_require_kyc: bool = True

    # Monitoring. An empty token disables /metrics.
    metrics_token: str = ""
    audit_verify_interval_seconds: int = 900
    worker_metrics_port: int = 9101

    @model_validator(mode="after")
    def _validate_security(self) -> "Settings":
        if len(self.secret_key) < MIN_SECRET_LENGTH or self.secret_key.startswith(
            "change-me"
        ):
            raise ValueError(
                f"SECRET_KEY must be a random value of at least {MIN_SECRET_LENGTH} "
                "characters. Run scripts/init_env.sh."
            )
        if not self.admin_keys:
            raise ValueError("ADMIN_API_KEYS is required. Run scripts/init_env.sh.")
        self.service_keys  # fail fast on malformed entries
        if not self.encryption_keys:
            raise ValueError("DATA_ENCRYPTION_KEYS is required. Run init_env.sh.")
        for key in self.encryption_keys:
            Fernet(key)  # raises ValueError for a malformed key
        if self.environment == "production" and self.ocr_service_url == "mock":
            raise ValueError("The mock OCR service cannot be used in production.")
        if self.environment == "production" and not self.fx_rates_url:
            raise ValueError("FX_RATES_URL is required in production.")
        return self

    @property
    def sanctions_required(self) -> bool:
        return self.sanctions_screening_enabled or self.environment == "production"

    @property
    def approval_required(self) -> bool:
        if self.rules_require_approval is None:
            return self.environment == "production"
        return self.rules_require_approval

    @property
    def admin_keys(self) -> Dict[str, APIKey]:
        return _parse_keys(self.admin_api_keys, "ADMIN_API_KEYS")

    @property
    def service_keys(self) -> Dict[str, APIKey]:
        return _parse_keys(self.service_api_keys, "SERVICE_API_KEYS")

    @property
    def encryption_keys(self) -> List[str]:
        return _split_list(self.data_encryption_keys)

    @property
    def cors_origin_list(self) -> List[str]:
        return _split_list(self.cors_origins)

    @property
    def trusted_proxies(self) -> List[str]:
        return _split_list(self.trusted_proxy_hosts)

    @property
    def private_webhook_hosts(self) -> List[str]:
        return [h.lower() for h in _split_list(self.webhook_allowed_private_hosts)]


settings = Settings()
