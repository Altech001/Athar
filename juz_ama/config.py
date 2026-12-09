import os
from collections.abc import Mapping
from dataclasses import dataclass, field

from dotenv import dotenv_values


class ConfigError(ValueError):
    pass


def environment() -> dict[str, str | None]:
    return dotenv_values(".env") | dict(os.environ)


def required(values: Mapping[str, str | None], key: str) -> str:
    value = values.get(key)
    if not value:
        raise ConfigError(f"Set {key} in .env or the environment.")
    return value


@dataclass(frozen=True, slots=True)
class DatabaseConfig:
    uri: str = field(repr=False)
    auth_token: str | None = field(default=None, repr=False)

    @property
    def remote(self) -> bool:
        return self.uri.startswith(("libsql://", "https://"))

    @classmethod
    def from_env(cls, values: Mapping[str, str | None]) -> "DatabaseConfig":
        config = cls(required(values, "DB_URI"), values.get("TURSO_AUTH_TOKEN"))
        if config.remote and not config.auth_token:
            raise ConfigError("Set TURSO_AUTH_TOKEN to access the Turso database in DB_URI.")
        if not config.remote and ("://" in config.uri or config.uri.startswith(":memory:")):
            raise ConfigError("DB_URI must be a Turso URL or a local SQLite file path.")
        return config


@dataclass(frozen=True, slots=True)
class R2Config:
    endpoint: str
    bucket: str
    access_key_id: str = field(repr=False)
    secret_access_key: str = field(repr=False)

    @classmethod
    def from_env(cls, values: Mapping[str, str | None]) -> "R2Config":
        if (values.get("STORAGE_PROVIDER") or "r2").strip().casefold() not in {"r2", "s3"}:
            raise ConfigError("STORAGE_PROVIDER must be r2 or s3 for Cloudflare R2.")
        endpoint = required(values, "R2_ENDPOINT_URL")
        if not endpoint.startswith("https://"):
            raise ConfigError("R2_ENDPOINT_URL must be an HTTPS account endpoint.")
        return cls(
            endpoint,
            required(values, "R2_BUCKET_NAME"),
            required(values, "R2_ACCESS_KEY_ID"),
            required(values, "R2_SECRET_ACCESS_KEY"),
        )
