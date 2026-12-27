"""Loads config/app-config.json5. A mistake in it stops the server at startup, not while cooking."""

import os
from pathlib import Path
from typing import Annotated, Literal

import json5
from pydantic import BaseModel, ConfigDict, Field, model_validator

ROOT = Path(__file__).resolve().parents[1]
CONFIG_FILE = ROOT / "config" / "app-config.json5"
ENV_FILE = ROOT / ".env"

Seconds = Annotated[float, Field(gt=0, allow_inf_nan=False)]
Count = Annotated[int, Field(gt=0)]


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Server(Section):
    host: str
    port: Count
    allowed_hosts: list[str]
    log_level: str
    oven_read_cache_seconds: Seconds
    oven_read_wait_seconds: Seconds
    connection_close_seconds: Count


class LoginProvider(Section):
    auth_url: str
    token_url: str
    scope: str | None


class Miele(Section):
    api_url: str
    request_timeout_seconds: Seconds
    token_refresh_margin_seconds: Seconds
    device_type: int
    login_provider: str
    login_wait_minutes: Seconds
    login_redirect_uri: str
    login_providers: dict[str, LoginProvider]

    @model_validator(mode="after")
    def provider_exists(self):
        if self.login_provider not in self.login_providers:
            raise ValueError("login_provider must be one of login_providers")
        return self


class Oven(Section):
    poll_seconds: Seconds
    confirm_poll_seconds: Seconds
    load_limit_seconds: Seconds
    start_limit_seconds: Seconds
    preheat_limit_seconds: Seconds
    stop_limit_seconds: Seconds
    steam_reduction_limit_seconds: Seconds
    shut_off_limit_seconds: Seconds
    lost_contact_seconds: Seconds
    unsafe_retry_seconds: Seconds
    user_wait_seconds: Seconds


class Run(Section):
    max_steps: Count
    ready_limit_seconds: Seconds
    ready_poll_seconds: Seconds
    history_events: Count


class NewStep(Section):
    program_id: int
    celsius: int
    minutes: Count


class Web(Section):
    refresh_seconds: Seconds
    page_lost_seconds: Seconds
    auto_disable_seconds: Seconds
    dev_port: Count
    new_step: NewStep


class Planner(Section):
    model: str
    effort: Literal["low", "medium", "high", "xhigh", "max"]
    request_timeout_seconds: Seconds
    max_question_chars: Count
    max_exchanges: Count


class Settings(Section):
    server: Server
    miele: Miele
    oven: Oven
    run: Run
    web: Web
    planner: Planner


def secret(name: str) -> str:
    """From the environment or .env; empty if it is in neither."""
    if value := os.environ.get(name):
        return value
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() == name:
                return value.strip().strip("'\"")
    return ""


def load(path: Path = CONFIG_FILE) -> Settings:
    values = json5.loads(path.read_text(encoding="utf-8"))
    # A container needs another address than this computer; docker-compose.yml sets these.
    server = values.get("server", {})
    if host := os.environ.get("COOKING_HOST"):
        server["host"] = host
    if port := os.environ.get("COOKING_PORT"):
        server["port"] = port
    if names := os.environ.get("COOKING_ALLOWED_HOSTS"):
        server["allowed_hosts"] = [name.strip() for name in names.split(",")]
    return Settings.model_validate(values)


settings = load()
