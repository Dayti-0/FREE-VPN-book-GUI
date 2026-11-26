"""Lecture du site VPNBook : identifiants, liste des serveurs et profils OpenVPN.

Depuis la refonte du site (2025-2026), VPNBook :
- affiche le mot de passe en texte (balise ``<code>`` de la carte « VPN Credentials »
  et FAQ JSON-LD) au lieu de l'ancienne image ``password.php`` ;
- publie l'état des serveurs (protocoles, charge) via ``/api/status`` ;
- génère les profils OpenVPN via ``/api/openvpn?hostname=...&protocol=...``.
"""

from __future__ import annotations

import itertools
import json
import logging
import re
from collections.abc import Iterable

import requests
from bs4 import BeautifulSoup

from vpnbook_gui.constants import (
    DEFAULT_USERNAME,
    FALLBACK_SERVERS,
    FREEVPN_URL,
    HTTP_TIMEOUT,
    OPENVPN_CONFIG_API_URL,
    OPENVPN_PAGE_URL,
    OPENVPN_TRANSPORTS,
    PPTP_PAGE_URL,
    STATUS_API_URL,
    USER_AGENT,
)
from vpnbook_gui.models import Credentials, Server, ServerList, is_valid_server_hostname

log = logging.getLogger(__name__)

MAX_CONFIG_SIZE = 512 * 1024


class VPNBookError(Exception):
    """Le site VPNBook est injoignable ou a renvoyé des données inattendues."""


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #
def make_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": USER_AGENT,
            # Page anglaise : structure stable, pas de redirection vers /fr/...
            "Accept-Language": "en-US,en;q=0.8",
        }
    )
    return session


def _get(session: requests.Session | None, url: str, **kwargs) -> requests.Response:
    session = session or make_session()
    try:
        response = session.get(url, timeout=HTTP_TIMEOUT, **kwargs)
    except requests.RequestException as exc:
        raise VPNBookError(f"Impossible de joindre {url} : {exc}") from exc
    if response.status_code != 200:
        raise VPNBookError(f"{url} a répondu avec le code HTTP {response.status_code}")
    return response


# --------------------------------------------------------------------------- #
# Identifiants
# --------------------------------------------------------------------------- #
_PASSWORD_LABELS = ("password", "mot de passe", "passwort", "hasło", "contraseña", "senha", "şifre", "пароль")
_USERNAME_LABELS = ("username", "nom d'utilisateur", "benutzername", "nazwa użytkownika", "usuario")

# « Password: ztene8z. » / « Mot de passe : ztene8z. » (FAQ et JSON-LD)
_PASSWORD_TEXT_RE = re.compile(
    r"(?:password|mot de passe|passwort|hasło|contraseña|senha|şifre|пароль)\s*[:：]\s*"
    r"([^\s<>\"']+?)\.?(?=\s|<|\"|$)",
    re.IGNORECASE,
)
_USERNAME_TEXT_RE = re.compile(
    r"(?:username|nom d'utilisateur|benutzername)\s*[:：]\s*([^\s<>\"']+?)\.?(?=\s|<|\"|$)",
    re.IGNORECASE,
)
_DATE_RE = re.compile(
    r"(?:last updated|last changed on|dernière mise à jour|pour la dernière fois le)\s*:?\s*"
    r"([A-Za-zéûô]{3,9}\.? \d{1,2},? \d{4}|\d{1,2} [A-Za-zéûô]{3,9}\.? \d{4})",
    re.IGNORECASE,
)


def _looks_like_secret(value: str) -> bool:
    return 3 <= len(value) <= 64 and not any(ch.isspace() for ch in value) and value.isprintable()


def _label_value(soup: BeautifulSoup, labels: Iterable[str]) -> str | None:
    """Valeur du ``<code>`` qui suit un ``<label>`` (carte « VPN Credentials »)."""
    wanted = tuple(labels)
    for label in soup.find_all("label"):
        text = label.get_text(" ", strip=True).lower()
        if text in wanted:
            code = label.find_next("code")
            if code:
                value = code.get_text(strip=True)
                if _looks_like_secret(value):
                    return value
    return None


def _json_ld_texts(soup: BeautifulSoup) -> list[str]:
    """Textes des réponses de la FAQ publiée en JSON-LD (schema.org FAQPage)."""
    texts: list[str] = []
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
        except (TypeError, ValueError):
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if not isinstance(item, dict):
                continue
            for entity in item.get("mainEntity") or []:
                if isinstance(entity, dict):
                    answer = entity.get("acceptedAnswer") or {}
                    if isinstance(answer, dict) and isinstance(answer.get("text"), str):
                        texts.append(answer["text"])
    return texts


def parse_credentials(html: str) -> Credentials:
    """Extrait l'identifiant et le mot de passe d'une page VPNBook.

    Plusieurs méthodes sont essayées, de la plus structurée à la plus tolérante,
    pour résister aux petits changements du site.
    """
    soup = BeautifulSoup(html, "html.parser")
    page_text = soup.get_text(" ", strip=True)
    faq_texts = _json_ld_texts(soup)
    date_match = next(filter(None, (_DATE_RE.search(t) for t in [page_text, *faq_texts])), None)
    updated = date_match.group(1) if date_match else ""

    # 1) Carte « VPN Credentials » : <label>Password</label> ... <code>xxxx</code>
    password = _label_value(soup, _PASSWORD_LABELS)
    username = _label_value(soup, _USERNAME_LABELS)

    # 2) Même carte, sans dépendre de la langue : le <code> qui suit « vpnbook »
    if not password:
        codes = [c.get_text(strip=True) for c in soup.find_all("code")]
        for current, following in itertools.pairwise(codes):
            if current.lower() == DEFAULT_USERNAME and _looks_like_secret(following):
                username, password = current, following
                break

    # 3) FAQ (JSON-LD puis texte visible) : « Username: vpnbook. Password: xxxx. »
    if not password:
        for text in [*faq_texts, page_text]:
            match = _PASSWORD_TEXT_RE.search(text)
            if match and _looks_like_secret(match.group(1)):
                password = match.group(1)
                user_match = _USERNAME_TEXT_RE.search(text)
                if user_match:
                    username = user_match.group(1)
                break

    if not password:
        raise VPNBookError("Mot de passe introuvable sur la page VPNBook (le site a peut-être changé).")
    return Credentials(username=username or DEFAULT_USERNAME, password=password, updated=updated, source="site")


def fetch_credentials(session: requests.Session | None = None) -> Credentials:
    """Récupère les identifiants actuels sur vpnbook.com."""
    session = session or make_session()
    errors = []
    for url in (PPTP_PAGE_URL, OPENVPN_PAGE_URL, FREEVPN_URL):
        try:
            return parse_credentials(_get(session, url).text)
        except VPNBookError as exc:
            errors.append(str(exc))
    raise VPNBookError("Impossible de récupérer le mot de passe VPNBook :\n- " + "\n- ".join(errors))


# --------------------------------------------------------------------------- #
# Serveurs
# --------------------------------------------------------------------------- #
def _country_from_id(server_id: str) -> str:
    match = re.match(r"[a-z]+", server_id.lower())
    code = match.group(0).upper() if match else ""
    return "GB" if code == "UK" else code


def parse_status(data: object) -> list[Server]:
    """Convertit la réponse JSON de ``/api/status`` en liste de serveurs VPN."""
    if not isinstance(data, dict) or not isinstance(data.get("servers"), list):
        raise VPNBookError("Réponse inattendue de l'API de statut VPNBook.")
    servers: list[Server] = []
    for item in data["servers"]:
        if not isinstance(item, dict) or item.get("kind", "vpn") != "vpn":
            continue  # les proxys web ne nous intéressent pas
        hostname = str(item.get("hostname", "")).strip().lower()
        if not is_valid_server_hostname(hostname):
            log.warning("Nom d'hôte ignoré : %r", hostname)
            continue
        server_id = str(item.get("id") or hostname.split(".")[0])
        protocols = tuple(p for p in item.get("protocols") or () if isinstance(p, str))
        level = item.get("level") if isinstance(item.get("level"), str) else None
        load = item.get("load")
        stale = bool(item.get("stale"))
        unknown = stale or item.get("reporting") is False or level == "unknown"
        if isinstance(load, bool) or not isinstance(load, (int, float)) or unknown:
            load, level = None, None  # charge inconnue (serveur qui ne remonte plus de mesures)
        servers.append(
            Server(
                id=server_id,
                hostname=hostname,
                country_code=str(item.get("country") or _country_from_id(server_id)).upper(),
                country_name=str(item.get("countryName") or ""),
                name=str(item.get("name") or ""),
                protocols=protocols,
                online=item.get("status", "online") == "online",
                load=float(load) if load is not None else None,
                level=level,
                stale=stale,
            )
        )
    return servers


def parse_server_table(html: str) -> list[Server]:
    """Solution de repli : lit le tableau « Server addresses and login » de /freevpn."""
    soup = BeautifulSoup(html, "html.parser")
    servers: dict[str, Server] = {}
    for row in soup.find_all("tr"):
        header = row.find("th")
        cells = row.find_all("td")
        hostname = header.get_text(strip=True).lower() if header else ""
        if not cells or not is_valid_server_hostname(hostname):
            continue
        server_id = hostname.split(".")[0]
        protocols: tuple[str, ...] = ()
        if len(cells) > 1:
            protocols = tuple(p.strip() for p in cells[1].get_text().split(",") if p.strip())
        servers[hostname] = Server(
            id=server_id,
            hostname=hostname,
            country_code=_country_from_id(server_id),
            country_name=cells[0].get_text(strip=True),
            protocols=protocols,
        )
    return list(servers.values())


def fallback_servers() -> list[Server]:
    return [
        Server(id=sid, hostname=host, country_code=country, protocols=protocols)
        for sid, country, host, protocols in FALLBACK_SERVERS
    ]


def _sort_key(server: Server) -> tuple:
    return (server.country_fr, server.id)


def fetch_servers(session: requests.Session | None = None) -> ServerList:
    """Récupère la liste des serveurs (API, puis page HTML, puis liste intégrée)."""
    session = session or make_session()
    try:
        servers = parse_status(_get(session, STATUS_API_URL).json())
        if servers:
            return ServerList(sorted(servers, key=_sort_key), source="api")
    except (VPNBookError, ValueError) as exc:
        log.warning("API de statut indisponible : %s", exc)
    try:
        servers = parse_server_table(_get(session, FREEVPN_URL).text)
        if servers:
            return ServerList(sorted(servers, key=_sort_key), source="page")
    except VPNBookError as exc:
        log.warning("Page des serveurs indisponible : %s", exc)
    return ServerList(sorted(fallback_servers(), key=_sort_key), source="secours")


# --------------------------------------------------------------------------- #
# Profils OpenVPN
# --------------------------------------------------------------------------- #
# Directives capables d'exécuter des commandes, de charger du code ou d'interférer
# avec le pilotage de l'application : supprimées du profil téléchargé, car
# OpenVPN tourne avec les droits administrateur.
_FORBIDDEN_DIRECTIVES = frozenset(
    {
        "up", "down", "route-up", "route-pre-down", "ipchange", "tls-verify",
        "auth-user-pass-verify", "client-connect", "client-disconnect", "learn-address",
        "plugin", "management", "management-client", "management-hold",
        "management-query-passwords", "management-client-user", "management-client-group",
        "log", "log-append", "config", "cd", "chroot", "daemon", "writepid", "status",
        "iproute", "askpass", "service", "msg-channel", "tls-export-cert", "user", "group",
    }
)
_INLINE_BLOCK_RE = re.compile(r"^<(/?)([a-z0-9-]+)>$", re.IGNORECASE)


def sanitize_openvpn_config(text: str, expected_host: str | None = None) -> tuple[str, list[str]]:
    """Vérifie un profil OpenVPN et retire les directives dangereuses.

    Retourne le profil nettoyé et la liste des avertissements.
    """
    if len(text) > MAX_CONFIG_SIZE:
        raise VPNBookError("Profil OpenVPN anormalement volumineux.")
    warnings: list[str] = []
    output: list[str] = []
    remotes: list[str] = []
    is_client = False
    inline_block: str | None = None

    for raw_line in text.replace("\r\n", "\n").split("\n"):
        line = raw_line.strip()
        block = _INLINE_BLOCK_RE.match(line)
        if inline_block:
            output.append(raw_line)
            if block and block.group(1) == "/" and block.group(2).lower() == inline_block:
                inline_block = None
            continue
        if block and not block.group(1):
            inline_block = block.group(2).lower()
            output.append(raw_line)
            continue
        if not line or line[0] in "#;":
            output.append(raw_line)
            continue
        parts = line.split()
        directive = parts[0].lower().lstrip("-")
        if directive in _FORBIDDEN_DIRECTIVES:
            warnings.append(f"directive « {directive} » retirée du profil")
            continue
        if directive == "script-security" and (len(parts) < 2 or parts[1] not in ("0", "1")):
            warnings.append("directive « script-security » retirée du profil")
            continue
        if directive == "auth-user-pass":
            # Les identifiants sont transmis par l'interface de gestion, jamais par fichier.
            output.append("auth-user-pass")
            continue
        if directive in ("client", "tls-client"):
            is_client = True
        if directive == "remote" and len(parts) >= 2:
            remotes.append(parts[1].lower())
        output.append(raw_line)

    if inline_block:
        raise VPNBookError(f"Profil OpenVPN tronqué (bloc <{inline_block}> non fermé).")
    if not is_client or not remotes:
        raise VPNBookError("Le fichier reçu n'est pas un profil OpenVPN client valide.")
    for remote in remotes:
        if not is_valid_server_hostname(remote) and not re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", remote):
            raise VPNBookError(f"Serveur inattendu dans le profil OpenVPN : {remote}")
    if expected_host and expected_host.lower() not in remotes:
        warnings.append(f"le profil pointe vers {', '.join(remotes)} et non vers {expected_host}")
    return "\n".join(output).rstrip("\n") + "\n", warnings


def download_openvpn_config(
    hostname: str, transport: str, session: requests.Session | None = None
) -> tuple[str, list[str]]:
    """Télécharge le profil OpenVPN d'un serveur pour un port donné (tcp443, udp53…)."""
    if not is_valid_server_hostname(hostname):
        raise VPNBookError(f"Nom de serveur invalide : {hostname!r}")
    if transport not in OPENVPN_TRANSPORTS:
        raise VPNBookError(f"Port OpenVPN inconnu : {transport!r}")
    response = _get(session, OPENVPN_CONFIG_API_URL, params={"hostname": hostname, "protocol": transport})
    if len(response.content) > MAX_CONFIG_SIZE:
        raise VPNBookError("Profil OpenVPN anormalement volumineux.")
    return sanitize_openvpn_config(response.text, expected_host=hostname)
