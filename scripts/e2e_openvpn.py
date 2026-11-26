"""Test de bout en bout : vraie connexion OpenVPN à un serveur VPNBook.

Utilisé par la CI (runner Windows avec OpenVPN installé) et utilisable à la main :

    python scripts/e2e_openvpn.py

La connexion est faite en split tunneling : le trafic de la machine n'est pas
redirigé, seul le tunnel est établi puis fermé.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vpnbook_gui.backends import OpenVPNBackend, VPNError
from vpnbook_gui.constants import PROTO_OPENVPN
from vpnbook_gui.vpnbook_client import fetch_credentials, fetch_servers


def main() -> int:
    # La console Windows de la CI n'est pas en UTF-8 : on évite les erreurs d'encodage
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    servers = fetch_servers()
    credentials = fetch_credentials()
    print(f"{len(servers.servers)} serveurs ({servers.source}), mot de passe du {credentials.updated or '?'}")
    candidates = sorted(
        (s for s in servers.for_protocol(PROTO_OPENVPN) if s.online),
        key=lambda s: (s.stale, s.load if s.load is not None else 0.6),
    )
    backend = OpenVPNBackend(connect_timeout=60)
    reason = backend.unavailable_reason()
    if reason:
        print(reason)
        return 2
    print("OpenVPN :", " ".join(backend.command()))
    for server in candidates[:3]:
        print(f"\n=== {server.hostname} ({server.country_name}, charge {server.load}) ===")
        try:
            backend.connect(server, credentials, split_tunneling=True, log=print, transport="tcp443")
        except VPNError as exc:
            print("ÉCHEC :", exc.full_message())
            continue
        print(f"CONNECTÉ : IP dans le VPN = {backend.vpn_ip}")
        ok = backend.is_connected()
        backend.disconnect(print)
        print("Déconnecté :", not backend.is_active())
        return 0 if ok and not backend.is_active() else 1
    log_file = backend.workdir / "openvpn.log"
    if log_file.exists():
        print("\n--- fin du journal OpenVPN ---")
        print("\n".join(log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-40:]))
    return 1


if __name__ == "__main__":
    sys.exit(main())
