"""Role foundation (0.10.0): DOCUMENTED, NOT ENFORCED.

The controller is a single-operator local application today, so every request is treated as ADMINISTRATOR and
nothing is ever refused for role reasons. What this module provides is the permission MAP the API is written
against: each sensitive action names the minimum role it needs, so enforcement can be switched on later by
changing `ENFORCED` and supplying a real identity - without touching the endpoints.

    OPERATOR       remote control, launch applications, run saved fleet actions, view / control the screen wall
    ENGINEER       + screen wall slot assignments, discovery, pairing, commissioning, diagnostics, maintenance mode, locations/tags/groups
    ADMINISTRATOR  + screen wall create / rename / duplicate / delete, networks, credentials/provisioning accounts, backup/restore, application configuration,
                   security settings, import, device replacement
"""
from __future__ import annotations

from typing import Dict

ROLES = ("OPERATOR", "ENGINEER", "ADMINISTRATOR")
ENFORCED = False
CURRENT_ROLE = "ADMINISTRATOR"

ACTIONS: Dict[str, str] = {
    # operator
    "remote.control": "OPERATOR", "app.launch": "OPERATOR", "fleet_action.run": "OPERATOR",
    "screenwall.view": "OPERATOR", "screenwall.control": "OPERATOR",
    "apps.view": "OPERATOR", "device.view": "OPERATOR", "search": "OPERATOR", "notifications.manage": "OPERATOR",
    "ipads.view": "OPERATOR",
    # engineer
    "discovery.run": "ENGINEER", "pairing.run": "ENGINEER", "commissioning.run": "ENGINEER",
    "diagnostics.run": "ENGINEER", "maintenance.set": "ENGINEER", "device.edit": "ENGINEER",
    "location.manage": "ENGINEER", "tag.manage": "ENGINEER", "group.manage": "ENGINEER",
    "view.manage": "ENGINEER", "bulk.edit": "ENGINEER", "snapshot.create": "ENGINEER",
    "apps.signin": "ENGINEER", "apps.library": "ENGINEER", "supportbundle.create": "ENGINEER", "export.csv": "ENGINEER", "screenwall.edit": "ENGINEER",
    "ipads.manage": "ENGINEER",
    # administrator
    "network.manage": "ADMINISTRATOR", "credentials.manage": "ADMINISTRATOR", "provisioning.configure": "ADMINISTRATOR",
    "backup.create": "ADMINISTRATOR", "backup.restore": "ADMINISTRATOR", "snapshot.restore": "ADMINISTRATOR",
    "settings.security": "ADMINISTRATOR", "import.csv": "ADMINISTRATOR", "device.replace": "ADMINISTRATOR",
    "device.remove": "ADMINISTRATOR", "database.recover": "ADMINISTRATOR",
    "screenwall.manage": "ADMINISTRATOR", "apps.accounts.manage": "ADMINISTRATOR", "apps.assign": "ENGINEER",
}


def allowed(role: str, action: str) -> bool:
    need = ACTIONS.get(action, "ADMINISTRATOR")
    return ROLES.index(role) >= ROLES.index(need)


def describe() -> dict:
    return {"enforced": ENFORCED, "current_role": CURRENT_ROLE, "roles": list(ROLES),
            "actions": [{"action": a, "minimum_role": r} for a, r in sorted(ACTIONS.items())]}
