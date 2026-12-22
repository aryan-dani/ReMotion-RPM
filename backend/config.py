from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict

import yaml
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / ".env")


@lru_cache(maxsize=1)
def load_config(config_path: str | None = None) -> Dict[str, Any]:
    path = Path(config_path) if config_path else ROOT_DIR / "config" / "thresholds.yaml"
    with path.open("r", encoding="utf-8") as fh:
        cfg: Dict[str, Any] = yaml.safe_load(fh)

    db_override = os.getenv("RPM_DB_PATH")
    if db_override:
        cfg["storage"]["sqlite_path"] = db_override

    token_var = cfg.get("security", {}).get("token_env_var", "RPM_API_TOKEN")
    cfg["resolved_api_token"] = os.getenv(token_var) or cfg["security"]["default_dev_token"]

    cors_var = cfg.get("security", {}).get("cors_origins_env_var", "RPM_CORS_ORIGINS")
    raw_cors = os.getenv(cors_var, "").strip()
    if raw_cors:
        cfg["resolved_cors_origins"] = [o.strip() for o in raw_cors.split(",") if o.strip()]
    else:
        cfg["resolved_cors_origins"] = list(
            cfg.get("security", {}).get(
                "default_cors_origins", ["http://127.0.0.1:5173", "http://localhost:5173"]
            )
        )
    return cfg
