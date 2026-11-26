"""Structures de données partagées par les différents modules."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from vpnbook_gui.constants import ALLOWED_SERVER_DOMAINS, COUNTRY_NAMES_FR, LOAD_LEVELS_FR

_HOST_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HOSTNAME_RE = re.compile(rf"^{_HOST_LABEL}(?:\.{_HOST_LABEL})+$")


def is_valid_server_hostname(hostname: str) -> bool:
    """Vérifie qu'un nom d'hôte est syntaxiquement valide et appartient à VPNBook.

    Le nom d'hôte provient du site web puis est passé à PowerShell, à rasdial
    et à OpenVPN : on refuse tout ce qui n'est pas un nom DNS simple.
    """
    if not isinstance(hostname, str) or len(hostname) > 253:
        return False
    hostname = hostname.lower()
    if not _HOSTNAME_RE.match(hostname):
        return False
    return any(hostname == d or hostname.endswith("." + d) for d in ALLOWED_SERVER_DOMAINS)


@dataclass(frozen=True)
class Server:
    """Un serveur VPN VPNBook."""

    id: str
    hostname: str
    country_code: str
    country_name: str = ""
    name: str = ""
    protocols: tuple[str, ...] = ()
    online: bool = True
    load: float | None = None  # charge relative entre 0 et 1, si connue
    level: str | None = None  # low / moderate / high / veryHigh / unknown
    # Le serveur ne remonte plus de mesures au site (« No recent report ») :
    # constaté en novembre 2026, ces serveurs refusaient les connexions OpenVPN.
    stale: bool = False

    def supports(self, protocol: str) -> bool:
        return protocol.lower() in (p.lower() for p in self.protocols)

    @property
    def country_fr(self) -> str:
        return COUNTRY_NAMES_FR.get(self.country_code.upper(), self.country_name or self.country_code)

    @property
    def load_label(self) -> str:
        """Libellé de charge en français (vide si inconnue)."""
        return LOAD_LEVELS_FR.get(self.level or "", "")


@dataclass(frozen=True)
class Credentials:
    """Identifiants VPNBook (communs à OpenVPN et PPTP)."""

    username: str
    password: str
    updated: str = ""  # date de dernière modification annoncée par le site
    source: str = "site"  # "site" ou "cache"


@dataclass
class ServerList:
    """Liste de serveurs et origine de cette liste."""

    servers: list[Server] = field(default_factory=list)
    source: str = "api"  # "api", "page" ou "secours"

    def for_protocol(self, protocol: str) -> list[Server]:
        return [s for s in self.servers if s.supports(protocol)]

    def by_id(self, server_id: str) -> Server | None:
        return next((s for s in self.servers if s.id == server_id), None)
