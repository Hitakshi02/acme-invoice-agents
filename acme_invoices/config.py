"""Settings and business policy. Every threshold lives here, not in the agents."""

import os
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Policy:
    # Invoices above this need the deeper review the brief asks for.
    review_threshold: Decimal = Decimal("10000")
    # Totals this close below the threshold get the same review, so splitting or
    # shaving an invoice does not avoid it.
    near_threshold_ratio: Decimal = Decimal("0.95")
    # Rounding allowance when recomputing totals.
    amount_tolerance: Decimal = Decimal("0.05")
    # A unit price this far above catalogue needs a person. Smaller gaps are noted.
    price_hold_ratio: Decimal = Decimal("1.25")
    # Payment terms and due date may differ by this many days.
    terms_tolerance_days: int = 3
    max_extraction_attempts: int = 3
    max_critique_rounds: int = 2
    max_tool_calls: int = 8
    max_file_bytes: int = 5_000_000


@dataclass(frozen=True)
class Settings:
    db_path: Path = ROOT / "inventory.db"
    log_path: Path = ROOT / "logs" / "events.jsonl"
    # The samples are dated January 2026, so "today" is fixed by default.
    as_of: date = date(2026, 1, 30)
    mode: str = "auto"  # auto | grok | offline
    api_key: str = field(default="", repr=False)
    model: str = "grok-4.7"
    base_url: str = "https://api.grok.com/v1"
    timeout_seconds: float = 120.0
    policy: Policy = field(default_factory=Policy)

    @classmethod
    def from_env(cls, **overrides) -> "Settings":
        load_dotenv(ROOT / ".env")
        values = {
            "api_key": os.getenv("XAI_API_KEY", ""),
            "model": os.getenv("ACME_LLM_MODEL", cls.model),
            "base_url": os.getenv("ACME_LLM_BASE_URL", cls.base_url),
            "mode": os.getenv("ACME_MODE", cls.mode),
        }
        if os.getenv("ACME_AS_OF"):
            values["as_of"] = date.fromisoformat(os.environ["ACME_AS_OF"])
        if os.getenv("ACME_DB_PATH"):
            values["db_path"] = Path(os.environ["ACME_DB_PATH"])
        if os.getenv("ACME_LOG_PATH"):
            values["log_path"] = Path(os.environ["ACME_LOG_PATH"])
        values.update({k: v for k, v in overrides.items() if v is not None})
        return cls(**values)

    @property
    def use_model(self) -> bool:
        if self.mode == "offline":
            return False
        if self.mode == "grok" and not self.api_key:
            raise ValueError("Grok mode needs XAI_API_KEY. Set it, or use --mode offline.")
        return bool(self.api_key)


def load_dotenv(path: Path) -> None:
    """Read simple KEY=value lines. Real environment variables win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.strip().partition("=")
        if separator and not key.startswith("#") and value.strip():
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))
