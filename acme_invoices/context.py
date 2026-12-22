"""What every agent can reach during one run."""

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .config import Settings
from .db import Database, now
from .llm import Model, ModelError
from .payment import mock_payment

log = logging.getLogger("acme_invoices")
EventListener = Callable[[str, str, dict], None]


def log_to_file(path: Path) -> None:
    """Write every audit event to a JSON-lines file as well."""
    log.setLevel(logging.INFO)
    log.propagate = False
    if not log.handlers:
        path.parent.mkdir(parents=True, exist_ok=True)
        log.addHandler(logging.FileHandler(path, encoding="utf-8"))


@dataclass
class RunContext:
    run_id: str
    settings: Settings
    db: Database
    model: Model | None = None
    pay_fn: Callable = mock_payment
    listener: EventListener | None = None
    warnings: list[str] = field(default_factory=list)

    def emit(self, agent: str, message: str, **data) -> None:
        """Record one step in the audit trail, the log file and any live view."""
        self.db.add_event(self.run_id, agent, message, data)
        event = {"time": now(), "run_id": self.run_id, "agent": agent, "message": message, **data}
        log.info(json.dumps(event, default=str))
        if self.listener:
            self.listener(agent, message, data)

    def lose_model(self, agent: str, error: ModelError) -> None:
        """Finish this run on rules alone after the model fails."""
        self.model = None
        self.warnings.append(f"Grok was unavailable, so this run finished offline. {error}")
        self.emit(agent, "Grok is unavailable; continuing offline", error=str(error))
