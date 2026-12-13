"""Home Assistant notifications (a persistent notification in the sidebar), through the
Supervisor's proxy to Home Assistant Core. Needs homeassistant_api: true in config.yaml.
Outside Home Assistant (no SUPERVISOR_TOKEN) it only logs."""

from __future__ import annotations

import logging
import os

import requests

log = logging.getLogger(__name__)
URL = "http://supervisor/core/api/services/persistent_notification/create"


def notify(title: str, message: str, notification_id: str | None = None) -> bool:
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        log.info("(no Home Assistant to notify) %s: %s", title, message)
        return False
    body = {"title": title, "message": message}
    if notification_id:
        body["notification_id"] = notification_id
    try:
        r = requests.post(URL, json=body, headers={"Authorization": f"Bearer {token}"}, timeout=15)
        r.raise_for_status()
        return True
    except requests.RequestException as e:
        log.warning("Could not send the Home Assistant notification (%s): %s", e, message)
        return False
