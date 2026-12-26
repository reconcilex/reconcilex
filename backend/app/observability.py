"""Small JSON event logger with an explicit privacy-safe field surface."""

import json
import logging
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger("reconcilex.events")


def log_event(event: str, **fields: Any) -> None:
    """Write one JSON log line; callers supply only reviewed operational fields."""
    payload = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "event": event,
        **fields,
    }
    logger.info(json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str))

