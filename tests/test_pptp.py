import base64
import os
import subprocess
import sys
import uuid

import pytest

from vpnbook_gui import system
from vpnbook_gui.backends import pptp
from vpnbook_gui.backends.base import VPNError
from vpnbook_gui.models import Credentials, Server

PL134 = Server(id="pl134", hostname="pl134.vpnbook.com", country_code="PL", protocols=("Outline", "PPTP"))
FR200 = Server(id="fr200", hostname="fr200.vpnbook.com", country_code="FR", protocols=("OpenVPN",))


def test_ps_quote_escapes_apostrophes():
    assert pptp._ps_quote("L'été") == "'L''été'"


def test_build_profile_script():
    script = pptp.build_profile_script("VPN_PPTP", "pl134.vpnbook.com", split_tunneling=False)
    assert "$name = 'VPN_PPTP'" in script
    assert "$server = 'pl134.vpnbook.com'" in script
    assert "TunnelType = 'Pptp'" in script
    assert "SplitTunneling = $false" in script
    assert "Set-VpnConnection @params" in script and "Add-VpnConnection @params" in script
    assert "SplitTunneling = $true" in pptp.build_profile_script("VPN_PPTP", "pl134.vpnbook.com", True)


def test_build_profile_script_rejects_injection():
    with pytest.raises(VPNError):
        pptp.build_profile_script("VPN_PPTP", "x'; Remove-Item C:\\ -Recurse; '", False)


@pytest.mark.parametrize(
    "output, returncode, code, fragment",
    [
        ("Remote Access error 691 - The remote connection was denied because the user name and password "
         "combination you provided is not recognized.", 691, 691, "mot de passe"),
        ("Erreur d'accès à distance 691 - La connexion à distance a été refusée.", 691, 691, "Récupérer"),
        ("Erreur d'accès à distance 619 - Impossible d'établir une connexion.", 619, 619, "GRE"),
        ("Remote Access error 807 - The network connection between your computer and the VPN server was "
         "interrupted.", 807, 807, "interrompue"),
        ("", 800, 800, "injoignable"),
        ("Remote Access error 999 - unknown", 1, None, "Échec"),
        ("Remote Access error 720 - xyz", 720, 720, "négociation IP"),
    ],
)
def test_parse_ras_error(output, returncode, code, fragment):
    parsed_code, message = pptp.parse_ras_error(output, returncode)
    assert parsed_code == code
    assert fragment in message


@pytest.mark.parametrize(
    "output, expected",
    [
        ("Connected to\nVPN_PPTP\nCommand completed successfully.\n", True),
        ("Connecté à\r\nVPN_PPTP\r\nLa commande s'est terminée correctement.\r\n", True),
        ("No connections\nCommand completed successfully.\n", False),
        ("Aucune connexion\nLa commande s'est terminée correctement.\n", False),
        ("Connected to\nVPN_PPTP_2\nCommand completed successfully.\n", False),
    ],
)
def test_parse_rasdial_status(output, expected):
    assert pptp.parse_rasdial_status(output, "VPN_PPTP") is expected


class FakeRun:
    """Simule system.run et mémorise les commandes lancées."""

    def __init__(self, dial_returncode=0, dial_output="Command completed successfully."):
        self.commands = []
        self.dial_returncode = dial_returncode
        self.dial_output = dial_output

    def __call__(self, args, timeout=60, input_text=None):
        self.commands.append(list(args))
        exe = os.path.basename(args[0]).lower()
        if exe.startswith("rasdial") and len(args) == 1:
            return subprocess.CompletedProcess(args, 0, "No connections\nCommand completed successfully.\n", "")
        if exe.startswith("rasdial") and len(args) == 4:
            return subprocess.CompletedProcess(args, self.dial_returncode, self.dial_output, "")
        return subprocess.CompletedProcess(args, 0, "", "")


@pytest.fixture
def fake_windows(monkeypatch):
    fake = FakeRun()
    monkeypatch.setattr(system, "IS_WINDOWS", True)
    monkeypatch.setattr(system, "run", fake)
    return fake


def decode_powershell(command):
    encoded = command[command.index("-EncodedCommand") + 1]
    return base64.b64decode(encoded).decode("utf-16-le")


def test_connect_runs_expected_commands(fake_windows):
    states = []
    backend = pptp.PPTPBackend()
    backend.on_state_change = lambda state, detail: states.append(state)
    logs = []
    backend.connect(PL134, Credentials("vpnbook", "p&ss w0rd"), split_tunneling=False, log=logs.append)

    status, profile, dial = fake_windows.commands
    assert status[1:] == []
    assert "-NoProfile" in profile and "-NonInteractive" in profile
    assert "$server = 'pl134.vpnbook.com'" in decode_powershell(profile)
    # le mot de passe est un argument séparé : aucun shell, donc aucun risque d'injection
    assert dial[1:] == ["VPN_PPTP", "vpnbook", "p&ss w0rd"]
    assert states == ["CONNECTED"]


def test_connect_auth_failure(fake_windows):
    fake_windows.dial_returncode = 691
    fake_windows.dial_output = "Remote Access error 691 - access denied."
    with pytest.raises(VPNError) as info:
        pptp.PPTPBackend().connect(PL134, Credentials("vpnbook", "old"), split_tunneling=False, log=print)
    assert info.value.auth_failed is True
    assert "691" in str(info.value)


def test_connect_refuses_openvpn_only_server(fake_windows):
    with pytest.raises(VPNError, match="ne propose pas le PPTP"):
        pptp.PPTPBackend().connect(FR200, Credentials("vpnbook", "x"), split_tunneling=False, log=print)
    assert fake_windows.commands == []


def test_unavailable_outside_windows(monkeypatch):
    monkeypatch.setattr(system, "IS_WINDOWS", False)
    backend = pptp.PPTPBackend()
    assert "Windows" in backend.unavailable_reason()
    assert backend.is_connected() is False
    with pytest.raises(VPNError):
        backend.connect(PL134, Credentials("vpnbook", "x"), split_tunneling=False, log=print)


@pytest.mark.skipif(sys.platform != "win32" or not os.environ.get("VPNBOOK_WINDOWS_INTEGRATION"),
                    reason="test Windows réel (activer avec VPNBOOK_WINDOWS_INTEGRATION=1)")
def test_profile_script_on_real_windows():
    """Crée, met à jour puis supprime une vraie connexion VPN Windows (sans se connecter)."""
    name = f"VPNBookGUI-Test-{uuid.uuid4().hex[:8]}"
    backend = pptp.PPTPBackend(connection_name=name)
    try:
        for split in (False, True):  # 1er passage : Add-VpnConnection ; 2e : Set-VpnConnection
            result = backend._powershell(pptp.build_profile_script(name, "pl134.vpnbook.com", split))
            assert result.returncode == 0, result.stderr
        assert backend.configured_server() == "pl134.vpnbook.com"
        assert backend.is_connected() is False
    finally:
        backend._powershell(f"Remove-VpnConnection -Name {pptp._ps_quote(name)} -Force -ErrorAction SilentlyContinue")
