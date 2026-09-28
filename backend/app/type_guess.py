"""Device-type guess for new agent devices on the Pending page.

The admin still confirms the type when approving; after approval the admin's type is final and the sync
never changes it again (see providers/zabbix.py sync_hosts).

Inputs (all from the agent, see docs/zabbix-items.md):
- OS: orbit.inventory os.product_type (workstation | server | domain_controller) and os.name
- chassis: orbit.inventory chassis (rack | server | desktop | laptop | vm | other | unknown), from
  Win32_SystemEnclosure.ChassisTypes and the model name (virtual machines)
- rdp_role: the host has the "Orbit RDP Server" template (orbit.sessions item), i.e. it was installed with
  the rdp_server role
- users_seen: distinct user names logged in now (orbit.users) plus those in its logon history
- rdp_users: distinct user names in remote sessions now (a CLIENTNAME) plus RDP logons (type 10)
- rdp_client_seen: its host name shows up as the client of a session on one of Orbit's RDP servers

Rules (decision in docs/project/DECISIONS.md, 2026-09-25):
1. No OS data yet: rdp_role -> rdp_server, else pc.
2. Client OS (Windows 10/11): rdp_client when it opens sessions on Orbit's RDP servers, else pc.
3. Server OS on a rack / server / blade chassis or a virtual machine: rdp_server when it has the RDP role
   or RDP users, else server.
4. Server OS on a desktop, tower, laptop or other chassis: shared_pc when more than one user was seen
   (a desktop that several people use, e.g. over RDP), else server.
5. Server OS with an unknown chassis (older agent): rdp_server with the RDP role, else server.
"""

from __future__ import annotations

from dataclasses import dataclass

RACK_CHASSIS = frozenset({"rack", "server", "vm"})
DESKTOP_CHASSIS = frozenset({"desktop", "laptop", "other"})
SERVER_PRODUCT_TYPES = frozenset({"server", "domain_controller"})

CHASSIS_TEXT = {
    "rack": "Rack chassis",
    "server": "Server chassis",
    "vm": "Virtual machine",
    "desktop": "Desktop chassis",
    "laptop": "Laptop",
    "other": "Desktop-type chassis",
}


@dataclass(frozen=True)
class TypeGuess:
    type: str
    reason: str


def _n(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def is_server_os(os_name: str, product_type: str) -> bool:
    if product_type in SERVER_PRODUCT_TYPES:
        return True
    if product_type == "workstation":
        return False
    return "server" in os_name.lower()


def guess_device_type(
    *,
    os_name: str = "",
    product_type: str = "",
    chassis: str = "",
    rdp_role: bool = False,
    users_seen: int = 0,
    rdp_users: int = 0,
    rdp_client_seen: bool = False,
) -> TypeGuess:
    os_name = (os_name or "").strip()
    product_type = (product_type or "").strip().lower()
    chassis = (chassis or "").strip().lower()
    if not os_name and not product_type:
        if rdp_role:
            return TypeGuess("rdp_server", "Installed as an RDP server, no inventory yet")
        return TypeGuess("pc", "No inventory from the agent yet")

    if not is_server_os(os_name, product_type):
        os_text = os_name or "Client Windows"
        if rdp_client_seen:
            return TypeGuess("rdp_client", f"{os_text}, opens sessions on your RDP servers")
        if chassis == "laptop":
            return TypeGuess("pc", f"Laptop, {os_text}")
        return TypeGuess("pc", f"{os_text} (client Windows)")

    if chassis in RACK_CHASSIS:
        where = CHASSIS_TEXT[chassis]
        if rdp_users > 0:
            return TypeGuess("rdp_server", f"{where}, {_n(rdp_users, 'RDP user')}")
        if rdp_role:
            return TypeGuess("rdp_server", f"{where}, installed as an RDP server")
        return TypeGuess("server", f"{where}, no RDP users")

    if chassis in DESKTOP_CHASSIS:
        where = CHASSIS_TEXT[chassis]
        if users_seen > 1:
            return TypeGuess("shared_pc", f"{where} with Windows Server, {_n(users_seen, 'user')} seen")
        return TypeGuess("server", f"{where} with Windows Server, {_n(users_seen, 'user')} seen")

    if rdp_role:
        return TypeGuess("rdp_server", "Windows Server installed as an RDP server (chassis not reported)")
    return TypeGuess("server", "Windows Server (chassis not reported)")
