"""Mesure de la latence vers les serveurs VPN.

La v1 lançait ``ping`` et analysait sa sortie, ce qui dépendait de la langue de
Windows, ouvrait des consoles et échouait quand l'ICMP est filtré. On mesure
désormais le temps d'ouverture d'une connexion TCP sur le port du service VPN
(443 pour OpenVPN, 1723 pour PPTP), avec ``ping`` en dernier recours.
"""

from __future__ import annotations

import re
import socket
import subprocess
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor

from vpnbook_gui import system

# time=12ms, time<1ms, temps=12 ms, Zeit=12ms, time=12.3 ms (Linux), czas=12ms...
_PING_TIME_RE = re.compile(
    r"(?:time|temps|zeit|tiempo|tempo|czas|tijd|süre|время)\s*([=<])\s*(\d+(?:[.,]\d+)?)\s*ms",
    re.IGNORECASE,
)


def _tcp_probe(host: str, port: int, timeout: float) -> tuple[float | None, bool]:
    """(latence en ms ou None, connexion activement refusée ?)."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return None, False
    refused = False
    for family, socktype, proto, _canon, address in infos:
        with socket.socket(family, socktype, proto) as sock:
            sock.settimeout(timeout)
            start = time.perf_counter()
            try:
                sock.connect(address)
            except ConnectionRefusedError:
                refused = True
                continue
            except OSError:
                continue
            return (time.perf_counter() - start) * 1000, False
    return None, refused


def tcp_latency(host: str, port: int, timeout: float = 2.0) -> float | None:
    """Durée (ms) d'établissement d'une connexion TCP, ou None si injoignable."""
    return _tcp_probe(host, port, timeout)[0]


def parse_ping_output(output: str) -> float | None:
    """Extrait le temps de réponse d'une sortie de ``ping`` (toutes langues courantes)."""
    match = _PING_TIME_RE.search(output or "")
    if not match:
        return None
    value = float(match.group(2).replace(",", "."))
    return value if match.group(1) == "=" else min(value, 1.0)  # « time<1ms »


def ping_latency(host: str, timeout: float = 2.0) -> float | None:
    """Latence ICMP via la commande ``ping`` du système."""
    if system.IS_WINDOWS:
        args = ["ping", "-n", "1", "-w", str(int(timeout * 1000)), host]
    elif system.IS_MACOS:
        args = ["ping", "-c", "1", "-t", str(max(1, int(timeout))), host]
    else:
        args = ["ping", "-c", "1", "-W", str(max(1, int(timeout))), host]
    try:
        result = system.run(args, timeout=timeout + 3)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return parse_ping_output(result.stdout)


def measure_latency(host: str, ports: Iterable[int] = (443,), timeout: float = 2.0) -> float | None:
    """Latence vers un serveur : TCP sur les ports indiqués, puis ICMP.

    Si tous les ports refusent la connexion, le serveur répond mais son service
    VPN est arrêté : on retourne None sans essayer ``ping`` (qui le ferait
    paraître joignable).
    """
    ports = tuple(ports)
    refusals = 0
    for port in ports:
        latency, refused = _tcp_probe(host, port, timeout)
        if latency is not None:
            return latency
        refusals += refused
    if ports and refusals == len(ports):
        return None
    return ping_latency(host, timeout)


def measure_many(
    hosts: Iterable[tuple[str, Iterable[int]]],
    timeout: float = 2.0,
    measure: Callable[..., float | None] = measure_latency,
) -> dict[str, float | None]:
    """Mesure plusieurs serveurs en parallèle : ``{hôte: latence_ms ou None}``."""
    items = list(hosts)
    if not items:
        return {}
    with ThreadPoolExecutor(max_workers=min(16, len(items))) as pool:
        futures = {host: pool.submit(measure, host, tuple(ports), timeout) for host, ports in items}
        return {host: future.result() for host, future in futures.items()}
