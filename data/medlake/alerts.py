"""Failure alerts, shared by the Dagster job and the command-line pipeline.

An alert never carries data: job, step, run id, the error class and a short count-only detail.
It is appended to <lake>/alerts.jsonl and, if ALERT_WEBHOOK_URL is set (https only), POSTed there."""
import json
import logging
import os
import urllib.request
from datetime import datetime, timezone

from medlake.config import lake_dir

logger = logging.getLogger("medlake.alerts")


def write(*, job: str, step: str, error: str, detail: str | None = None, run_id: str | None = None) -> dict:
    alert = {"at": datetime.now(timezone.utc).isoformat(), "job": job, "step": step, "run_id": run_id,
             "error": error}
    if detail:
        alert["detail"] = detail[:300]
    with open(lake_dir() / "alerts.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(alert) + "\n")
    url = os.getenv("ALERT_WEBHOOK_URL")
    if url and url.startswith("https://"):
        req = urllib.request.Request(url, data=json.dumps(alert).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=10).close()     # nosec B310 - https only (checked above)
        except OSError as exc:
            logger.warning("alert webhook failed: %s", type(exc).__name__)
    return alert
