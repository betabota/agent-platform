"""Pluggable external connectors (§13). Only A7 calls execute(), after token consumption."""
from __future__ import annotations

import json
import os
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import httpx

from ..config import get_settings
from ..errors import AgentError, PolicyViolation
from ..models import Integration
from ..policy import domain_matches
from ..util import hash_obj, utcnow


def resolve_secret(ref: str | None) -> str:
    if not ref:
        return ""
    if ref.startswith("env:"):
        return os.environ.get(ref[4:], "")
    raise PolicyViolation(f"référence de secret non supportée : {ref}")


class Connector:
    kind = "base"

    def __init__(self, integration: Integration):
        self.integration = integration

    def action_spec(self, action: str) -> dict:
        for a in self.integration.actions:
            if a["name"] == action:
                return a
        raise PolicyViolation(f"action {action} non déclarée pour {self.integration.code}")

    def execute(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError


class LocalOutbox(Connector):
    """Writes to var/outbox: a safe stand-in for a real external service (drafts + 'delivered' items)."""

    kind = "local_outbox"

    def execute(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        base = Path(get_settings().data_dir) / "outbox"
        folder = base / ("drafts" if action == "create_draft" else "delivered")
        folder.mkdir(parents=True, exist_ok=True)
        key = hash_obj({"action": action, "params": params})[:16]
        path = folder / f"{key}.json"
        if action == "create_draft" and path.exists():
            return {"status": "already_exists", "path": str(path), "idempotency_key": key}
        path.write_text(json.dumps({"action": action, "params": params, "at": utcnow().isoformat()},
                                   ensure_ascii=False, indent=2))
        return {"status": "ok", "path": str(path), "idempotency_key": key}


class SmtpEmail(Connector):
    kind = "smtp"

    def execute(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        cfg = self.integration.config
        if not cfg.get("host") or not cfg.get("from_addr"):
            raise AgentError("permanent", "smtp_not_configured", "intégration SMTP non configurée")
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = cfg["from_addr"], params["to"], params["subject"]
        msg.set_content(params["body"])
        try:
            with smtplib.SMTP(cfg["host"], int(cfg.get("port", 587)), timeout=30) as smtp:
                if cfg.get("starttls", True):
                    smtp.starttls(context=ssl.create_default_context())
                if cfg.get("username"):
                    smtp.login(cfg["username"], resolve_secret(self.integration.secret_ref))
                refused = smtp.send_message(msg)
        except (OSError, smtplib.SMTPException) as e:
            raise AgentError("permanent", "smtp_error", str(e)) from e
        return {"status": "sent", "refused": list(refused or {}), "message_id": msg.get("Message-ID")}


class Webhook(Connector):
    kind = "webhook"

    def execute(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        host = urlparse(params["url"]).hostname or ""
        if urlparse(params["url"]).scheme != "https" or not domain_matches(host, self.integration.egress_domains):
            raise PolicyViolation(f"URL de webhook hors liste autorisée : {params['url']}")
        headers = {}
        token = resolve_secret(self.integration.secret_ref)
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            r = httpx.post(params["url"], json=params["json"], headers=headers, timeout=get_settings().egress_timeout_s)
        except httpx.HTTPError as e:
            raise AgentError("permanent", "webhook_error", str(e)) from e
        if r.status_code >= 400:
            raise AgentError("permanent", f"http_{r.status_code}", r.text[:300])
        return {"status": "ok", "http_status": r.status_code}


REGISTRY: dict[str, Callable[[Integration], Connector]] = {
    "local_outbox": LocalOutbox,
    "smtp": SmtpEmail,
    "webhook": Webhook,
}


def get_connector(integration: Integration) -> Connector:
    if not integration.enabled:
        raise PolicyViolation(f"intégration {integration.code} désactivée (approbation GX requise)")
    factory = REGISTRY.get(integration.kind)
    if factory is None:
        raise PolicyViolation(f"type d'intégration inconnu : {integration.kind}")
    return factory(integration)
