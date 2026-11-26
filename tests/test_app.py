"""Tests de l'interface (nécessitent un affichage : xvfb-run sous Linux)."""

import os
import sys

import pytest

tk = pytest.importorskip("tkinter")
if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
    pytest.skip("pas d'affichage (lancez les tests avec xvfb-run)", allow_module_level=True)

from vpnbook_gui import app as app_module  # noqa: E402
from vpnbook_gui.backends.base import VPNBackend, VPNError  # noqa: E402
from vpnbook_gui.models import Credentials, Server, ServerList  # noqa: E402
from vpnbook_gui.settings import Settings  # noqa: E402

SERVERS = ServerList(
    servers=[
        Server(id="fr200", hostname="fr200.vpnbook.com", country_code="FR", protocols=("OpenVPN",), load=0.2,
               level="low"),
        Server(id="de20", hostname="de20.vpnbook.com", country_code="DE", protocols=("OpenVPN",)),
        Server(id="pl134", hostname="pl134.vpnbook.com", country_code="PL", protocols=("PPTP",)),
    ],
    source="api",
)


class FakeBackend(VPNBackend):
    requires_admin = False

    def __init__(self, protocol, fail_passwords=()):
        super().__init__()
        self.protocol = protocol
        self.fail_passwords = set(fail_passwords)
        self.connected = False
        self.attempts = []

    def unavailable_reason(self):
        return None

    def connect(self, server, credentials, *, split_tunneling, log, **options):
        self.attempts.append(credentials.password)
        if credentials.password in self.fail_passwords:
            raise VPNError("refusé", auth_failed=True)
        self.connected = True

    def disconnect(self, log):
        was, self.connected = self.connected, False
        return was

    def is_connected(self):
        return self.connected


@pytest.fixture
def window():
    backends = {"OpenVPN": FakeBackend("OpenVPN"), "PPTP": FakeBackend("PPTP")}
    try:
        app = app_module.App(settings=Settings(), autostart=False, backends=backends)
    except tk.TclError as exc:
        pytest.skip(f"Tk indisponible : {exc}")
    app.server_list = SERVERS
    app._populate_server_menu()
    yield app
    app.destroy()


def pump(app):
    """Exécute les rappels en attente (comme le ferait la boucle Tk)."""
    for _ in range(20):
        app.update()
        app._pump_ui_queue()


def test_server_menu_follows_protocol(window):
    labels = window.server_menu.cget("values")
    assert labels[0].startswith("France · fr200")
    assert len(labels) == 2
    window.protocol_var.set("PPTP")
    window._on_protocol_change()
    assert window.server_menu.cget("values") == ["Pologne · pl134"]
    assert not window.transport_menu.winfo_ismapped() or window.transport_menu.grid_info() == {}


def test_busy_state_disables_actions(window):
    window._set_busy(True, cancellable=True)
    assert window.connect_button.cget("state") == "disabled"
    assert window.disconnect_button.cget("text") == "Annuler"
    window._set_busy(False)
    assert window.connect_button.cget("state") == "normal"
    assert window.disconnect_button.cget("text") == "Se déconnecter"


def test_log_from_worker_thread_is_queued(window):
    import threading

    thread = threading.Thread(target=window.log, args=("depuis un thread",))
    thread.start()
    thread.join()
    pump(window)
    assert "depuis un thread" in window.log_box.get("1.0", "end")


def test_connect_worker_retries_with_new_password(window, monkeypatch):
    backend = window.backends["OpenVPN"]
    backend.fail_passwords = {"ancien"}
    monkeypatch.setattr(app_module, "fetch_credentials", lambda: Credentials("vpnbook", "nouveau", "Nov 25, 2026"))
    used = window._connect_worker("OpenVPN", SERVERS.servers[0], Credentials("vpnbook", "ancien"), False, "tcp443")
    assert used.password == "nouveau"
    assert backend.attempts == ["ancien", "nouveau"]
    pump(window)
    assert window.password_entry.get() == "nouveau"


def test_connect_worker_does_not_retry_same_password(window, monkeypatch):
    backend = window.backends["OpenVPN"]
    backend.fail_passwords = {"ancien"}
    monkeypatch.setattr(app_module, "fetch_credentials", lambda: Credentials("vpnbook", "ancien"))
    with pytest.raises(VPNError):
        window._connect_worker("OpenVPN", SERVERS.servers[0], Credentials("vpnbook", "ancien"), False, "tcp443")
    assert backend.attempts == ["ancien"]


def test_connect_worker_disconnects_other_protocol(window):
    window.backends["PPTP"].connected = True
    window._connect_worker("OpenVPN", SERVERS.servers[0], Credentials("vpnbook", "x"), False, "tcp443")
    assert window.backends["PPTP"].connected is False
    assert window.backends["OpenVPN"].connected is True


def test_connected_then_lost(window):
    window._on_connected("OpenVPN", SERVERS.servers[0], Credentials("vpnbook", "x"))
    assert window.status_label.cget("text") == "Connecté · fr200 (OpenVPN)"
    assert "###" in window.log_box.get("1.0", "end")  # logo ASCII du pays
    window._on_backend_state("OpenVPN", "DISCONNECTED", "connexion perdue")
    assert window.active is None
    assert window.status_label.cget("text") == "Déconnecté"


def test_best_server_preselected_until_user_choice(window):
    window._on_latencies({"fr200.vpnbook.com": 90.0, "de20.vpnbook.com": 20.0})
    assert window._selected_server().id == "de20"  # 20 ms × 1,9 < 90 ms × 1,3
    label = next(lbl for lbl, s in window._label_to_server.items() if s.id == "fr200")
    window.server_var.set(label)
    window._on_server_change(label)
    window._on_latencies({"fr200.vpnbook.com": 95.0, "de20.vpnbook.com": 15.0})
    assert window._selected_server().id == "fr200"  # le choix de l'utilisateur est conservé
    assert window.settings.server_id == "fr200"


def test_autoconnect_waits_for_servers_and_password(window, monkeypatch):
    calls = []
    monkeypatch.setattr(window, "_on_connect_clicked", lambda server=None: calls.append(server.id))
    window._autoconnect_id = "de20"
    window._credentials_checked = False
    window._maybe_autoconnect()
    assert calls == []  # mot de passe pas encore vérifié
    window._apply_credentials(Credentials("vpnbook", "pw", "Nov 18, 2026"))
    assert calls == ["de20"]
    assert window.protocol_var.get() == "OpenVPN"
    assert window._selected_server().id == "de20"
    window._maybe_autoconnect()
    assert calls == ["de20"]  # une seule fois


def test_autoconnect_unknown_server_is_ignored(window, monkeypatch):
    calls = []
    monkeypatch.setattr(window, "_on_connect_clicked", lambda server=None: calls.append(server))
    window._autoconnect_id = "pl134"  # serveur PPTP uniquement
    window._credentials_checked = True
    window._maybe_autoconnect()
    assert calls == []
    assert "introuvable" in window.log_box.get("1.0", "end")
