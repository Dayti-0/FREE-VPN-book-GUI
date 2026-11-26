import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import fixture_text

from vpnbook_gui.backends.base import VPNError
from vpnbook_gui.backends.openvpn import OpenVPNBackend, _mgmt_quote, find_openvpn, prepare_config
from vpnbook_gui.models import Credentials, Server

FAKE_OPENVPN = Path(__file__).parent / "fake_openvpn.py"
SERVER = Server(id="fr200", hostname="fr200.vpnbook.com", country_code="FR", protocols=("WireGuard", "OpenVPN"))
PPTP_ONLY = Server(id="pl134", hostname="pl134.vpnbook.com", country_code="PL", protocols=("PPTP",))
GOOD = Credentials("vpnbook", "bonmotdepasse")


# --------------------------------------------------------------------------- #
# Préparation du profil
# --------------------------------------------------------------------------- #
def test_prepare_config_full_tunnel_uses_def1():
    text = prepare_config(fixture_text("sample.ovpn"), split_tunneling=False)
    assert "redirect-gateway def1" in text.splitlines()
    assert "pull-filter" not in text


def test_prepare_config_split_tunnel_removes_redirection():
    text = prepare_config(fixture_text("sample.ovpn"), split_tunneling=True)
    assert not any(line.startswith("redirect-gateway") for line in text.splitlines())
    assert text.rstrip().endswith('pull-filter ignore "redirect-gateway"')
    assert "<key>" in text  # blocs intégrés conservés


def test_prepare_config_keeps_existing_flags():
    text = prepare_config("client\nredirect-gateway def1 bypass-dhcp\n", split_tunneling=False)
    assert "redirect-gateway def1 bypass-dhcp" in text


def test_management_quoting():
    assert _mgmt_quote('a"b\\c d') == '"a\\"b\\\\c d"'


def test_find_openvpn_from_path(monkeypatch, tmp_path):
    monkeypatch.setattr(shutil, "which", lambda name: "/opt/openvpn/bin/openvpn" if name == "openvpn" else None)
    assert find_openvpn() == "/opt/openvpn/bin/openvpn"


# --------------------------------------------------------------------------- #
# Pilotage avec un faux OpenVPN (fonctionne sur tous les systèmes)
# --------------------------------------------------------------------------- #
def make_backend(workdir) -> OpenVPNBackend:
    return OpenVPNBackend(command=[sys.executable, str(FAKE_OPENVPN)], workdir=workdir, connect_timeout=20)


def profile(mode="ok") -> str:
    return f"# fake-mode: {mode}\n" + fixture_text("sample.ovpn")


def wait_until(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def test_connect_and_disconnect(tmp_path):
    backend = make_backend(tmp_path)
    states, logs = [], []
    backend.on_state_change = lambda state, detail: states.append((state, detail))
    backend.connect(SERVER, GOOD, split_tunneling=False, log=logs.append, config_text=profile())

    assert backend.is_connected() and backend.is_active()
    assert backend.vpn_ip == "10.8.0.2"
    assert (tmp_path / "session.json").exists()
    assert not (tmp_path / "management.pwd").exists()  # mot de passe de gestion supprimé après lecture
    assert "redirect-gateway def1" in (tmp_path / "vpnbook.ovpn").read_text()
    assert GOOD.password not in "\n".join(logs)  # le mot de passe n'apparaît jamais dans le journal

    assert backend.disconnect(logs.append) is True
    assert not backend.is_active()
    assert not (tmp_path / "session.json").exists()
    assert states[0] == ("CONNECTED", "10.8.0.2")
    assert states[-1] == ("DISCONNECTED", "")
    assert backend.disconnect(logs.append) is False  # plus rien à arrêter


def test_auth_failure(tmp_path):
    backend = make_backend(tmp_path)
    with pytest.raises(VPNError) as info:
        backend.connect(SERVER, Credentials("vpnbook", "ancien"), split_tunneling=False, log=lambda m: None,
                        config_text=profile())
    assert info.value.auth_failed is True
    assert not backend.is_active()


def test_startup_crash_is_explained(tmp_path):
    backend = make_backend(tmp_path)
    with pytest.raises(VPNError) as info:
        backend.connect(SERVER, GOOD, split_tunneling=False, log=lambda m: None, config_text=profile("crash"))
    assert "configuration" in str(info.value)
    assert "Options error" in info.value.details


def test_unreachable_server_gives_up(tmp_path):
    backend = make_backend(tmp_path)
    logs = []
    started = time.monotonic()
    with pytest.raises(VPNError, match="ne répond pas"):
        backend.connect(SERVER, GOOD, split_tunneling=False, log=logs.append, config_text=profile("unreachable"))
    assert time.monotonic() - started < 15
    assert not backend.is_active()


def test_connection_loss_is_reported(tmp_path):
    backend = make_backend(tmp_path)
    states, logs = [], []
    backend.on_state_change = lambda state, detail: states.append((state, detail))
    backend.connect(SERVER, GOOD, split_tunneling=False, log=logs.append, config_text=profile("drop"))
    assert wait_until(lambda: not backend.is_active())
    assert ("DISCONNECTED", "connexion perdue") in states
    assert any("perdue" in line for line in logs)


def test_detach_and_reattach(tmp_path):
    first = make_backend(tmp_path)
    first.connect(SERVER, GOOD, split_tunneling=True, log=lambda m: None, config_text=profile())
    pid = first.session["pid"]
    first.detach()  # l'application se ferme en laissant le VPN actif
    assert (tmp_path / "session.json").exists()

    second = make_backend(tmp_path)
    states = []
    second.on_state_change = lambda state, detail: states.append(state)
    assert second.reattach(lambda m: None) is True
    assert second.is_connected()
    assert second.session["pid"] == pid
    assert second.session["server_id"] == "fr200"
    assert second.disconnect(lambda m: None) is True
    assert not (tmp_path / "session.json").exists()
    assert "DISCONNECTED" in states


def test_reattach_without_session(tmp_path):
    assert make_backend(tmp_path).reattach(lambda m: None) is False


def test_reattach_with_stale_session(tmp_path):
    (tmp_path / "session.json").write_text('{"port": 1, "password": "x"}', encoding="utf-8")
    assert make_backend(tmp_path).reattach(lambda m: None) is False
    assert not (tmp_path / "session.json").exists()


def test_refuses_pptp_only_server(tmp_path):
    with pytest.raises(VPNError, match="ne propose pas OpenVPN"):
        make_backend(tmp_path).connect(PPTP_ONLY, GOOD, split_tunneling=False, log=lambda m: None,
                                       config_text=profile())


def test_missing_openvpn(monkeypatch, tmp_path):
    monkeypatch.setattr("vpnbook_gui.backends.openvpn.find_openvpn", lambda: None)
    backend = OpenVPNBackend(workdir=tmp_path)
    assert "OpenVPN" in backend.unavailable_reason()
    with pytest.raises(VPNError):
        backend.connect(SERVER, GOOD, split_tunneling=False, log=lambda m: None)


# --------------------------------------------------------------------------- #
# Intégration avec le vrai binaire OpenVPN et un serveur local (Linux, root)
# --------------------------------------------------------------------------- #
def _can_run_real_openvpn() -> bool:
    return (
        sys.platform.startswith("linux")
        and shutil.which("openvpn") is not None
        and shutil.which("openssl") is not None
        and hasattr(os, "geteuid") and os.geteuid() == 0
        and os.path.exists("/dev/net/tun")
    )


def _make_pki(directory: Path) -> None:
    def run(*args):
        subprocess.run(["openssl", *args], cwd=directory, check=True, capture_output=True)

    run("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.crt", "-days", "2",
        "-subj", "/CN=Test CA")
    run("req", "-newkey", "rsa:2048", "-nodes", "-keyout", "server.key", "-out", "server.csr", "-subj", "/CN=server")
    (directory / "ext.cnf").write_text(
        "basicConstraints=CA:FALSE\nkeyUsage=digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n")
    run("x509", "-req", "-in", "server.csr", "-CA", "ca.crt", "-CAkey", "ca.key", "-CAcreateserial",
        "-out", "server.crt", "-days", "2", "-extfile", "ext.cnf")


@pytest.mark.integration
@pytest.mark.skipif(not _can_run_real_openvpn(), reason="nécessite Linux, root, /dev/net/tun, openvpn et openssl")
def test_real_openvpn_against_local_server(tmp_path):
    pki = tmp_path / "pki"
    pki.mkdir()
    _make_pki(pki)
    check = pki / "check.sh"
    check.write_text('#!/bin/sh\n[ "$(sed -n 1p "$1")" = vpnbook ] && [ "$(sed -n 2p "$1")" = bonmotdepasse ]\n')
    check.chmod(0o755)
    port = 21194
    (pki / "server.conf").write_text(
        f"port {port}\nproto tcp-server\ndev tun\nserver 10.199.0.0 255.255.255.0\ntopology subnet\n"
        f"ca {pki}/ca.crt\ncert {pki}/server.crt\nkey {pki}/server.key\ndh none\nverify-client-cert none\n"
        f"username-as-common-name\nscript-security 2\nauth-user-pass-verify {check} via-file\ntmp-dir {pki}\n"
        "data-ciphers AES-256-GCM:AES-128-GCM\nverb 3\n"
    )
    server = subprocess.Popen(["openvpn", "--config", str(pki / "server.conf")], stdout=subprocess.DEVNULL,
                              stderr=subprocess.STDOUT)
    client_profile = (
        f"client\ndev tun\nproto tcp-client\nremote 127.0.0.1 {port}\nnobind\nifconfig-noexec\nroute-noexec\n"
        f"auth-user-pass\nverb 3\ndata-ciphers AES-256-GCM:AES-128-GCM\nredirect-gateway\n"
        f"<ca>\n{(pki / 'ca.crt').read_text()}</ca>\n"
    )
    try:
        time.sleep(1.5)
        backend = OpenVPNBackend(workdir=tmp_path / "client", connect_timeout=30)
        with pytest.raises(VPNError) as info:
            backend.connect(SERVER, Credentials("vpnbook", "faux"), split_tunneling=False, log=print,
                            config_text=client_profile)
        assert info.value.auth_failed

        backend.connect(SERVER, GOOD, split_tunneling=False, log=print, config_text=client_profile)
        assert backend.is_connected()
        assert backend.vpn_ip.startswith("10.199.0.")
        assert backend.disconnect(print)
        assert not backend.is_active()
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_failing_log_callback_does_not_break_monitoring(tmp_path):
    backend = make_backend(tmp_path)

    def broken_log(message):
        if message.startswith("[openvpn]"):
            raise UnicodeEncodeError("cp1252", message, 0, 1, "console non UTF-8")

    backend.connect(SERVER, GOOD, split_tunneling=False, log=broken_log, config_text=profile())
    assert backend.is_connected()
    assert backend.disconnect(lambda m: None)
