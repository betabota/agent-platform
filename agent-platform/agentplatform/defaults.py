"""Default registry content: the 8 agents (§3), their policies (§5) and integrations (§13)."""
from __future__ import annotations

AGENTS = [
    {
        "code": "M1", "name": "Manager / Orchestrateur", "capabilities": ["planning", "coordination", "reporting"],
        "role": "Comprendre la mission, construire le plan, répartir les tâches, préparer les approbations et le rapport final.",
        "definition": {"outputs": ["mission_plan", "mission_report"], "timeout_s": 900},
    },
    {
        "code": "A2", "name": "Research", "capabilities": ["research"],
        "role": "Collecter l'information (web autorisé, documents de mission) avec sources citées.",
        "definition": {"outputs": ["research_dossier", "source_capture"], "timeout_s": 1800},
    },
    {
        "code": "A3", "name": "Analysis", "capabilities": ["analysis"],
        "role": "Analyser, calculer en bac à sable sans réseau, synthétiser avec niveau de confiance.",
        "definition": {"outputs": ["analysis"], "timeout_s": 1800},
    },
    {
        "code": "A4", "name": "Writing", "capabilities": ["writing"],
        "role": "Rédiger rapports, notes et brouillons d'e-mails ; n'envoie rien.",
        "definition": {"outputs": ["document", "email_draft"], "timeout_s": 1800},
    },
    {
        "code": "A5", "name": "Validation", "capabilities": ["validation"],
        "role": "Contrôle qualité indépendant ; verdict approved / changes_requested / rejected.",
        "definition": {"outputs": ["validation_report"], "timeout_s": 1200},
    },
    {
        "code": "A6", "name": "Content Creator", "capabilities": ["content"],
        "role": "Créer posts, scripts, plans de présentation, calendriers éditoriaux ; ne publie rien.",
        "definition": {"outputs": ["content_asset"], "timeout_s": 1800},
    },
    {
        "code": "A7", "name": "Execution", "capabilities": ["execution"],
        "role": "Exécution technique interne (dossier d'implémentation, code exécuté en bac à sable sans réseau) et "
                "seul agent autorisé à exécuter les actions externes approuvées, avec jeton à usage unique.",
        "definition": {"outputs": ["execution_receipt", "implementation_package"], "timeout_s": 900},
    },
    {
        "code": "A8", "name": "Cybersecurity & Defense", "capabilities": ["security"],
        "role": "Surveiller, détecter, contenir ; strictement défensif.",
        "definition": {"outputs": ["incident_report"], "timeout_s": 600},
    },
]

_DENY_ALL = [{"tool": "*"}]

POLICIES: dict[str, dict] = {
    "M1": {
        "allow": [
            {"tool": "artifacts.read", "scope": "mission"},
            {"tool": "artifacts.write", "kinds": ["mission_plan", "mission_report"]},
            {"tool": "tasks.create"},
            {"tool": "approvals.request"},
            {"tool": "external.propose"},
            {"tool": "context.read"},
            {"tool": "context.write", "scope": "mission"},
            {"tool": "audit.read", "scope": "mission"},
            {"tool": "llm.complete"},
        ],
        "deny": _DENY_ALL,
        "budget": {"max_tokens_per_task": 100000},
    },
    "A2": {
        "allow": [
            {"tool": "artifacts.read", "scope": "mission"},
            {"tool": "artifacts.write", "kinds": ["research_dossier", "source_capture"]},
            {"tool": "web.search", "risk": "R2", "requires": "mission_scope", "limits": {"requests_per_task": 50}},
            {"tool": "web.fetch", "risk": "R2", "requires": "mission_scope", "limits": {"requests_per_task": 50}},
            {"tool": "context.read"},
            {"tool": "llm.complete"},
        ],
        "deny": _DENY_ALL,
        "data": {"external_content": "untrusted"},
        "budget": {"max_tokens_per_task": 200000},
    },
    "A3": {
        "allow": [
            {"tool": "artifacts.read", "scope": "mission"},
            {"tool": "artifacts.write", "kinds": ["analysis"]},
            {"tool": "sandbox.run"},
            {"tool": "context.read"},
            {"tool": "llm.complete"},
        ],
        "deny": _DENY_ALL,
    },
    "A4": {
        "allow": [
            {"tool": "artifacts.read", "scope": "mission"},
            {"tool": "artifacts.write", "kinds": ["document", "email_draft"]},
            {"tool": "context.read"},
            {"tool": "llm.complete"},
        ],
        "deny": _DENY_ALL,
    },
    "A5": {
        "allow": [
            {"tool": "artifacts.read", "scope": "mission"},
            {"tool": "artifacts.write", "kinds": ["validation_report"]},
            {"tool": "sandbox.run"},
            {"tool": "context.read"},
            {"tool": "llm.complete"},
        ],
        "deny": _DENY_ALL,
    },
    "A6": {
        "allow": [
            {"tool": "artifacts.read", "scope": "mission"},
            {"tool": "artifacts.write", "kinds": ["content_asset"]},
            {"tool": "sandbox.run"},
            {"tool": "context.read"},
            {"tool": "llm.complete"},
        ],
        "deny": _DENY_ALL,
    },
    "A7": {
        "allow": [
            {"tool": "artifacts.read", "scope": "approved_action"},
            {"tool": "artifacts.write", "kinds": ["execution_receipt", "implementation_package"]},
            {"tool": "sandbox.run"},
            {"tool": "external.execute", "requires": "approval_token"},
        ],
        "deny": _DENY_ALL,
    },
    "A8": {
        "allow": [
            {"tool": "artifacts.read", "scope": "all"},
            {"tool": "artifacts.write", "kinds": ["incident_report"]},
            {"tool": "audit.read", "scope": "all"},
            {"tool": "security.contain"},
            {"tool": "security.event"},
            {"tool": "approvals.request", "gates": ["G4"]},
            {"tool": "external.propose", "purpose": "incident_response"},
            {"tool": "sandbox.run"},
        ],
        "deny": _DENY_ALL,
    },
}

INTEGRATIONS = [
    {
        "code": "local_outbox", "name": "Boîte d'envoi locale (simulation de service externe)", "kind": "local_outbox",
        "actions": [
            {"name": "create_draft", "risk": "R3", "idempotent": True,
             "input_schema": {"type": "object", "required": ["title", "body"]}},
            {"name": "deliver", "risk": "R4", "idempotent": False,
             "input_schema": {"type": "object", "required": ["to", "title", "body"]}},
        ],
        "egress_domains": [], "enabled": True, "approved_by": "bootstrap",
    },
    {
        "code": "email_smtp", "name": "E-mail (SMTP)", "kind": "smtp",
        "actions": [
            {"name": "send_email", "risk": "R4", "idempotent": False,
             "input_schema": {"type": "object", "required": ["to", "subject", "body"]}},
        ],
        "config": {"host": "", "port": 587, "starttls": True, "username": "", "from_addr": ""},
        "egress_domains": [], "secret_ref": "env:AP_SMTP_PASSWORD", "enabled": False,
    },
    {
        "code": "webhook", "name": "Webhook HTTP (POST JSON)", "kind": "webhook",
        "actions": [
            {"name": "post_json", "risk": "R4", "idempotent": False,
             "input_schema": {"type": "object", "required": ["url", "json"]}},
        ],
        "egress_domains": [], "secret_ref": "env:AP_WEBHOOK_TOKEN", "enabled": False,
    },
]

GLOBAL_CONTEXT = {
    "rules.honesty": {
        "text": "Ne jamais présenter un résultat comme vérifié sans preuve. Citer les sources. Signaler les incertitudes.",
    },
    "rules.language": {"default": "fr"},
}
