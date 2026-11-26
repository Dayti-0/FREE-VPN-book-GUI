import json

import pytest
import requests
from conftest import FakeResponse, FakeSession, fixture_text

from vpnbook_gui import vpnbook_client as vc
from vpnbook_gui.constants import FREEVPN_URL, OPENVPN_CONFIG_API_URL, OPENVPN_PAGE_URL, PPTP_PAGE_URL, STATUS_API_URL
from vpnbook_gui.models import is_valid_server_hostname


# --------------------------------------------------------------------------- #
# Noms d'hôte
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "hostname, expected",
    [
        ("fr200.vpnbook.com", True),
        ("PL134.VPNBOOK.COM", True),
        ("ukproxy.vpnbook.net", True),
        ("vpnbook.com", True),
        ("evil.example.com", False),
        ("fr200.vpnbook.com.evil.com", False),
        ("x'; Remove-Item C:\\ -Recurse; '", False),
        ("fr200.vpnbook.com\nmalicious", False),
        ("-bad.vpnbook.com", False),
        ("", False),
        (None, False),
    ],
)
def test_is_valid_server_hostname(hostname, expected):
    assert is_valid_server_hostname(hostname) is expected


# --------------------------------------------------------------------------- #
# Identifiants
# --------------------------------------------------------------------------- #
def test_parse_credentials_from_credentials_card():
    creds = vc.parse_credentials(fixture_text("credentials_card.html"))
    assert creds.username == "vpnbook"
    assert creds.password == "t3stpw9"
    assert creds.updated == "Nov 18, 2026"
    assert creds.source == "site"


def test_parse_credentials_french_page():
    creds = vc.parse_credentials(fixture_text("credentials_card_fr.html"))
    assert (creds.username, creds.password) == ("vpnbook", "fr4ncais")
    assert creds.updated == "Nov 18, 2026"


def test_parse_credentials_from_json_ld_faq_only():
    creds = vc.parse_credentials(fixture_text("faq_only.html"))
    assert creds.password == "faqpw42"  # le point final de la phrase n'est pas inclus
    assert creds.updated == "Nov 18, 2026"


def test_parse_credentials_from_plain_text():
    html = "<p>Username: vpnbook. Password: abc.123. The same login works everywhere.</p>"
    assert vc.parse_credentials(html).password == "abc.123"


def test_parse_credentials_unknown_label_language_uses_code_order():
    html = "<div><label>Kullanıcı adı</label><code>vpnbook</code><label>Şifre?</label><code>tr9pass</code></div>"
    assert vc.parse_credentials(html).password == "tr9pass"


def test_parse_credentials_missing_password_raises():
    with pytest.raises(vc.VPNBookError):
        vc.parse_credentials("<html><body><p>Maintenance</p></body></html>")


def test_fetch_credentials_tries_next_page():
    session = FakeSession(
        {
            PPTP_PAGE_URL: FakeResponse(503, "Service Unavailable"),
            OPENVPN_PAGE_URL: FakeResponse(200, fixture_text("credentials_card.html")),
        }
    )
    creds = vc.fetch_credentials(session)
    assert creds.password == "t3stpw9"
    assert [url for url, _ in session.calls] == [PPTP_PAGE_URL, OPENVPN_PAGE_URL]


def test_fetch_credentials_all_pages_fail():
    pages = (PPTP_PAGE_URL, OPENVPN_PAGE_URL, FREEVPN_URL)
    session = FakeSession({url: requests.ConnectionError("hors ligne") for url in pages})
    with pytest.raises(vc.VPNBookError, match="mot de passe"):
        vc.fetch_credentials(session)


# --------------------------------------------------------------------------- #
# Serveurs
# --------------------------------------------------------------------------- #
def load_status():
    return json.loads(fixture_text("status.json"))


def test_parse_status_keeps_only_valid_vpn_servers():
    servers = {s.id: s for s in vc.parse_status(load_status())}
    assert set(servers) == {"pl140", "uk68", "de20", "fr200", "ca225"}  # ni proxy, ni nom d'hôte piégé
    assert servers["pl140"].protocols == ("Outline", "PPTP")
    assert servers["pl140"].supports("pptp") and not servers["pl140"].supports("OpenVPN")
    assert servers["uk68"].load == pytest.approx(0.48)
    assert servers["uk68"].load_label == "charge moyenne"
    assert servers["uk68"].country_fr == "Royaume-Uni"


def test_parse_status_stale_and_offline_servers():
    servers = {s.id: s for s in vc.parse_status(load_status())}
    assert servers["fr200"].load is None  # serveur qui ne remonte plus de mesures
    assert servers["fr200"].level is None
    assert servers["fr200"].stale is True
    assert servers["ca225"].stale is False  # jamais de rapport : inconnu, pas « en panne »
    assert servers["ca225"].online is False


@pytest.mark.parametrize("payload", [None, [], {"servers": "nope"}, {"totals": {}}])
def test_parse_status_rejects_unexpected_payload(payload):
    with pytest.raises(vc.VPNBookError):
        vc.parse_status(payload)


def test_parse_server_table():
    servers = vc.parse_server_table(fixture_text("server_table.html"))
    assert [s.id for s in servers] == ["us16", "uk205", "fr200", "pl134"]
    uk = servers[1]
    assert uk.country_code == "GB"
    assert uk.protocols == ("OpenVPN", "WireGuard")
    assert servers[3].supports("PPTP")


def test_fetch_servers_from_api():
    session = FakeSession({STATUS_API_URL: FakeResponse(json_data=load_status())})
    result = vc.fetch_servers(session)
    assert result.source == "api"
    assert len(result.for_protocol("PPTP")) == 2
    assert [s.country_fr for s in result.servers] == sorted(s.country_fr for s in result.servers)


def test_fetch_servers_falls_back_to_html_page():
    session = FakeSession(
        {
            STATUS_API_URL: FakeResponse(500, "erreur"),
            FREEVPN_URL: FakeResponse(200, fixture_text("server_table.html")),
        }
    )
    result = vc.fetch_servers(session)
    assert result.source == "page"
    assert result.by_id("pl134") is not None


def test_fetch_servers_falls_back_to_builtin_list():
    session = FakeSession({STATUS_API_URL: requests.Timeout("délai"), FREEVPN_URL: requests.Timeout("délai")})
    result = vc.fetch_servers(session)
    assert result.source == "secours"
    assert {s.id for s in result.for_protocol("PPTP")} == {"pl134", "pl140", "ca225"}
    assert all(is_valid_server_hostname(s.hostname) for s in result.servers)


# --------------------------------------------------------------------------- #
# Profils OpenVPN
# --------------------------------------------------------------------------- #
def test_sanitize_keeps_valid_profile():
    text = fixture_text("sample.ovpn")
    cleaned, warnings = vc.sanitize_openvpn_config(text, expected_host="fr200.vpnbook.com")
    assert warnings == []
    assert "remote fr200.vpnbook.com 443" in cleaned
    assert "<key>" in cleaned and "</key>" in cleaned


def test_sanitize_removes_dangerous_directives():
    text = (
        "client\nremote fr200.vpnbook.com 443\nscript-security 2\nup \"cmd /c calc.exe\"\n"
        "--plugin evil.dll\nauth-user-pass C:\\secret.txt\nmanagement 0.0.0.0 7505\nlog C:\\Windows\\x.log\n"
        "script-security 1\n<ca>\nup ce texte fait partie du certificat\n</ca>\n"
    )
    cleaned, warnings = vc.sanitize_openvpn_config(text, expected_host="fr200.vpnbook.com")
    lines = cleaned.splitlines()
    assert "up \"cmd /c calc.exe\"" not in lines
    assert "--plugin evil.dll" not in lines
    assert "script-security 2" not in lines
    assert "script-security 1" in lines  # valeur sans risque conservée
    assert "auth-user-pass" in lines and "C:\\secret.txt" not in cleaned
    assert not any(line.startswith(("management", "log ")) for line in lines)
    assert "up ce texte fait partie du certificat" in lines  # contenu des blocs intégrés intact
    assert len(warnings) == 5


@pytest.mark.parametrize(
    "text",
    [
        "remote fr200.vpnbook.com 443\n",  # pas de directive client
        "client\n",  # pas de serveur
        "client\nremote evil.example.com 443\n",  # serveur hors VPNBook
        "client\nremote fr200.vpnbook.com 443\n<ca>\n-----BEGIN CERTIFICATE-----\n",  # bloc non fermé
    ],
)
def test_sanitize_rejects_invalid_profiles(text):
    with pytest.raises(vc.VPNBookError):
        vc.sanitize_openvpn_config(text)


def test_sanitize_warns_when_remote_differs():
    _cleaned, warnings = vc.sanitize_openvpn_config("client\nremote 147.135.15.16 443\n", "us16.vpnbook.com")
    assert warnings and "147.135.15.16" in warnings[0]


def test_download_openvpn_config_sends_expected_parameters():
    session = FakeSession({OPENVPN_CONFIG_API_URL: FakeResponse(200, fixture_text("sample.ovpn"))})
    text, warnings = vc.download_openvpn_config("fr200.vpnbook.com", "udp53", session=session)
    assert "client" in text and warnings == []
    expected_params = {"hostname": "fr200.vpnbook.com", "protocol": "udp53"}
    assert session.calls == [(OPENVPN_CONFIG_API_URL, {"params": expected_params})]


@pytest.mark.parametrize("hostname, transport", [("evil.example.com", "tcp443"), ("fr200.vpnbook.com", "tcp1194")])
def test_download_openvpn_config_rejects_bad_input(hostname, transport):
    session = FakeSession({})
    with pytest.raises(vc.VPNBookError):
        vc.download_openvpn_config(hostname, transport, session=session)
    assert session.calls == []


def test_download_openvpn_config_http_error():
    session = FakeSession({OPENVPN_CONFIG_API_URL: FakeResponse(400, '{"error":"Invalid protocol"}')})
    with pytest.raises(vc.VPNBookError, match="400"):
        vc.download_openvpn_config("fr200.vpnbook.com", "tcp443", session=session)
