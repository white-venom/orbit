"""Orbit's auto-registration action for Linux agents, shared by zabbix-api-setup.py (first setup) and
import-templates.py (re-import on a running system). Plain Python 3.10+, no extra packages.

The Linux agent (agent/linux) registers with HostMetadata `orbit;linux;<pc|server>;key=<device_key>`:
  - "Orbit - Linux": metadata contains "orbit;linux" -> add the host, group Orbit/Pending, link "Orbit Linux",
    host inventory automatic (the same as the Windows actions).
  - The Windows actions ("Orbit - PCs", "Orbit - servers", "Orbit - RDP servers") also get the condition "does not
    contain orbit;linux". They don't match Linux metadata today ("orbit;linux;pc" does not contain "orbit;pc"); the
    extra condition keeps a Linux host away from "Orbit Windows" even if the metadata order ever changes.
PSK encryption is global (autoregistration.update in zabbix-psk-setup.py), so Linux agents register like Windows ones.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

LINUX_ACTION = "Orbit - Linux"
LINUX_META = "orbit;linux"
LINUX_TEMPLATE = "Orbit Linux"
WINDOWS_ACTIONS = ("Orbit - RDP servers", "Orbit - servers", "Orbit - PCs")
HOST_METADATA = 24  # action condition type
CONTAINS, NOT_CONTAINS = 2, 3  # operators: like / not like
EVAL_AND = 1

Call = Callable[[str, Any], Any]


def not_linux_condition() -> dict[str, Any]:
    return {"conditiontype": HOST_METADATA, "operator": NOT_CONTAINS, "value": LINUX_META}


def linux_action(pending_groupid: str, templateid: str) -> dict[str, Any]:
    """action.create parameters of "Orbit - Linux" (eventsource 2 = auto-registration)."""
    return {
        "name": LINUX_ACTION,
        "eventsource": 2,
        "status": 0,
        "filter": {
            "evaltype": 0,
            "conditions": [{"conditiontype": HOST_METADATA, "operator": CONTAINS, "value": LINUX_META}],
        },
        "operations": [
            {"operationtype": 2},  # add host
            {"operationtype": 4, "opgroup": [{"groupid": pending_groupid}]},  # add to host group
            {"operationtype": 6, "optemplate": [{"templateid": templateid}]},  # link template
            {"operationtype": 10, "opinventory": {"inventory_mode": 1}},  # inventory automatic
        ],
    }


def _has_not_linux(conditions: list[dict[str, Any]]) -> bool:
    return any(
        str(c.get("conditiontype")) == str(HOST_METADATA)
        and str(c.get("operator")) == str(NOT_CONTAINS)
        and c.get("value") == LINUX_META
        for c in conditions
    )


def windows_filter_update(action: dict[str, Any]) -> dict[str, Any] | None:
    """action.update parameters that add "does not contain orbit;linux" to a Windows action, or None when it has it."""
    conditions = list((action.get("filter") or {}).get("conditions") or [])
    if _has_not_linux(conditions):
        return None
    kept = [{"conditiontype": c["conditiontype"], "operator": c["operator"], "value": c["value"]} for c in conditions]
    return {
        "actionid": action["actionid"],
        "filter": {"evaltype": EVAL_AND, "conditions": [*kept, not_linux_condition()]},
    }


def ensure_linux_actions(call: Call, pending_groupid: str, log: Callable[..., None] = print) -> None:
    """Creates "Orbit - Linux" when missing and adds the "not Linux" condition to the Windows actions. Safe to run
    again. Needs the template "Orbit Linux" (import orbit-linux-template.yaml first)."""
    found = call("template.get", {"output": ["templateid"], "filter": {"host": [LINUX_TEMPLATE]}})
    if not found:
        raise RuntimeError(f"template '{LINUX_TEMPLATE}' missing: import orbit-linux-template.yaml first")
    templateid = str(found[0]["templateid"])
    if call("action.get", {"output": ["actionid"], "filter": {"name": [LINUX_ACTION]}}):
        log(f"action exists: {LINUX_ACTION}")
    else:
        call("action.create", linux_action(pending_groupid, templateid))
        log(f"action created: {LINUX_ACTION}")
    for a in call(
        "action.get",
        {"output": ["actionid", "name"], "selectFilter": "extend", "filter": {"name": list(WINDOWS_ACTIONS)}},
    ):
        update = windows_filter_update(a)
        if update is not None:
            call("action.update", update)
            log(f"action {a.get('name')}: Linux metadata excluded")
