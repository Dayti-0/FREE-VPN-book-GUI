"""Constantes de l'application (URLs, protocoles, serveurs de secours)."""

from __future__ import annotations

from vpnbook_gui import __version__

# --------------------------------------------------------------------------- #
# Site VPNBook
# --------------------------------------------------------------------------- #
BASE_URL = "https://www.vpnbook.com"
FREEVPN_URL = f"{BASE_URL}/freevpn"
PPTP_PAGE_URL = f"{BASE_URL}/freevpn/pptp-vpn"
OPENVPN_PAGE_URL = f"{BASE_URL}/freevpn/openvpn"
# API JSON utilisée par la page « Server Status » du site (serveurs, protocoles, charge)
STATUS_API_URL = f"{BASE_URL}/api/status"
# API utilisée par le bouton « Download .ovpn File » du site
OPENVPN_CONFIG_API_URL = f"{BASE_URL}/api/openvpn"

OPENVPN_DOWNLOAD_URL = "https://openvpn.net/community-downloads/"

HTTP_TIMEOUT = 15  # secondes
USER_AGENT = f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) VPNBookGUI/{__version__}"

DEFAULT_USERNAME = "vpnbook"

# Seuls ces domaines sont acceptés pour les serveurs (le nom d'hôte finit dans
# des commandes système et dans la configuration OpenVPN).
ALLOWED_SERVER_DOMAINS = ("vpnbook.com", "vpnbook.net")

# --------------------------------------------------------------------------- #
# Protocoles
# --------------------------------------------------------------------------- #
PROTO_OPENVPN = "OpenVPN"
PROTO_PPTP = "PPTP"
SUPPORTED_PROTOCOLS = (PROTO_OPENVPN, PROTO_PPTP)

# Ports proposés par VPNBook pour OpenVPN (identifiant API -> libellé)
OPENVPN_TRANSPORTS = {
    "tcp443": "TCP 443 (recommandé)",
    "tcp80": "TCP 80",
    "udp53": "UDP 53",
    "udp25000": "UDP 25000 (plus rapide)",
}
DEFAULT_OPENVPN_TRANSPORT = "tcp443"

# Ports TCP utilisés pour mesurer la latence selon le protocole
LATENCY_PORTS = {
    PROTO_OPENVPN: (443, 80),
    PROTO_PPTP: (1723,),
}

# Nom de la connexion VPN créée dans Windows pour PPTP (conservé depuis la v1)
PPTP_CONNECTION_NAME = "VPN_PPTP"

# --------------------------------------------------------------------------- #
# Pays
# --------------------------------------------------------------------------- #
COUNTRY_NAMES_FR = {
    "US": "États-Unis",
    "CA": "Canada",
    "GB": "Royaume-Uni",
    "UK": "Royaume-Uni",
    "DE": "Allemagne",
    "FR": "France",
    "PL": "Pologne",
    "NL": "Pays-Bas",
    "CH": "Suisse",
    "ES": "Espagne",
    "IT": "Italie",
}

LOAD_LEVELS_FR = {
    "low": "peu chargé",
    "moderate": "charge moyenne",
    "high": "chargé",
    "veryHigh": "très chargé",
}

# --------------------------------------------------------------------------- #
# Liste de secours si le site est injoignable (relevée en novembre 2026)
# (identifiant, pays, nom d'hôte, protocoles)
# --------------------------------------------------------------------------- #
FALLBACK_SERVERS = (
    ("us16", "US", "us16.vpnbook.com", ("OpenVPN", "WireGuard")),
    ("us178", "US", "us178.vpnbook.com", ("OpenVPN", "WireGuard")),
    ("ca149", "CA", "ca149.vpnbook.com", ("OpenVPN", "WireGuard")),
    ("ca196", "CA", "ca196.vpnbook.com", ("OpenVPN", "WireGuard")),
    ("uk205", "GB", "uk205.vpnbook.com", ("OpenVPN", "WireGuard")),
    ("uk68", "GB", "uk68.vpnbook.com", ("OpenVPN", "WireGuard")),
    ("de20", "DE", "de20.vpnbook.com", ("OpenVPN", "WireGuard")),
    ("de220", "DE", "de220.vpnbook.com", ("OpenVPN", "WireGuard")),
    ("fr200", "FR", "fr200.vpnbook.com", ("OpenVPN", "WireGuard")),
    ("fr231", "FR", "fr231.vpnbook.com", ("OpenVPN", "WireGuard")),
    ("pl134", "PL", "pl134.vpnbook.com", ("PPTP", "Outline")),
    ("pl140", "PL", "pl140.vpnbook.com", ("PPTP", "Outline")),
    ("ca225", "CA", "ca225.vpnbook.com", ("PPTP", "Outline")),
)
