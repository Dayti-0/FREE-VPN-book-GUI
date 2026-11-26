"""Choix et présentation des serveurs (fonctions pures, testables sans interface)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from vpnbook_gui.constants import LATENCY_PORTS, PROTO_OPENVPN, PROTO_PPTP
from vpnbook_gui.models import Server

UNKNOWN_LOAD = 0.6  # charge supposée quand le site ne la communique pas


def latency_ports(server: Server) -> tuple[int, ...]:
    """Ports TCP à sonder : ceux du service VPN réellement proposé par le serveur."""
    if server.supports(PROTO_OPENVPN):
        return LATENCY_PORTS[PROTO_OPENVPN]
    if server.supports(PROTO_PPTP):
        return LATENCY_PORTS[PROTO_PPTP]
    return (443,)


def server_score(server: Server, latency_ms: float | None) -> float:
    """Score d'un serveur (plus bas = meilleur) : latence pondérée par la charge.

    Un serveur chargé à 100 % « coûte » 2,5 fois sa latence : un serveur proche
    mais saturé est souvent plus lent qu'un serveur un peu plus lointain.
    """
    if latency_ms is None:
        return float("inf")
    load = server.load if server.load is not None else UNKNOWN_LOAD
    return latency_ms * (1 + 1.5 * load)


def pick_best_server(servers: Iterable[Server], latencies: Mapping[str, float | None]) -> Server | None:
    """Meilleur serveur parmi ``servers`` d'après les latences mesurées et la charge."""
    servers = list(servers)
    candidates = ([s for s in servers if s.online and not s.stale]
                  or [s for s in servers if s.online]
                  or servers)
    if not candidates:
        return None
    best = min(candidates, key=lambda s: server_score(s, latencies.get(s.hostname)))
    if server_score(best, latencies.get(best.hostname)) != float("inf"):
        return best
    # Aucune latence mesurable (réseau filtré) : on se rabat sur la charge
    return min(candidates, key=lambda s: s.load if s.load is not None else UNKNOWN_LOAD)


def format_server_label(server: Server, latency_ms: float | None) -> str:
    """Libellé affiché dans la liste, ex. « France · fr200 · 34 ms · charge faible »."""
    parts = [server.country_fr, server.id]
    if latency_ms is not None:
        parts.append(f"{latency_ms:.0f} ms")
    if server.load_label:
        parts.append(server.load_label)
    if server.stale:
        parts.append("sans rapport récent")
    if not server.online:
        parts.append("hors ligne")
    return " · ".join(parts)
