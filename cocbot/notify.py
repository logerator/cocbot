"""Phone alerts through ntfy (https://ntfy.sh): a free app, no account needed.

The bot POSTs a short message to https://ntfy.sh/<topic>; the ntfy app on the phone,
subscribed to the same topic, shows it as a notification. Anyone who knows the topic
can read it, so pick a long random one.
"""
from __future__ import annotations

import logging
import threading
import urllib.request

log = logging.getLogger(__name__)


def send(cfg: dict, title: str, message: str, block: bool = False) -> bool:
    """Send an alert if `notify.ntfy_topic` is set. Runs in the background unless `block`."""
    n = cfg.get("notify") or {}
    topic = str(n.get("ntfy_topic") or "").strip().strip("/")
    if not topic:
        return False
    url = str(n.get("ntfy_server") or "https://ntfy.sh").rstrip("/") + "/" + topic

    def post() -> None:
        req = urllib.request.Request(url, data=message.encode("utf-8"), method="POST",
                                     headers={"Title": title.encode("utf-8"), "Tags": "crossed_swords"})
        try:
            urllib.request.urlopen(req, timeout=10).close()
        except Exception as e:  # an alert that can't be sent must never stop the bot
            log.warning("Could not send the phone alert: %s", e)

    if block:
        post()
    else:
        threading.Thread(target=post, daemon=True, name="notify").start()
    return True
