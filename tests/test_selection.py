from vpnbook_gui.models import Server
from vpnbook_gui.selection import format_server_label, latency_ports, pick_best_server, server_score


def make(server_id, load=None, level=None, protocols=("OpenVPN",), online=True, country="FR"):
    return Server(id=server_id, hostname=f"{server_id}.vpnbook.com", country_code=country,
                  protocols=protocols, load=load, level=level, online=online)


def test_score_penalises_load():
    idle, busy = make("a", load=0.0), make("b", load=1.0)
    assert server_score(idle, 40) == 40
    assert server_score(busy, 40) == 100
    assert server_score(idle, None) == float("inf")


def test_pick_best_prefers_close_and_idle_server():
    servers = [make("near_busy", load=1.0), make("far_idle", load=0.1), make("offline", load=0.0, online=False)]
    latencies = {"near_busy.vpnbook.com": 30, "far_idle.vpnbook.com": 50, "offline.vpnbook.com": 1}
    # 30 × 2,5 = 75 contre 50 × 1,15 = 57,5 ; le serveur hors ligne est ignoré
    assert pick_best_server(servers, latencies).id == "far_idle"


def test_pick_best_without_any_latency_uses_load():
    servers = [make("a", load=0.9), make("b", load=0.2), make("c")]
    assert pick_best_server(servers, {}).id == "b"


def test_pick_best_with_only_offline_servers_still_answers():
    assert pick_best_server([make("x", online=False)], {"x.vpnbook.com": 20}).id == "x"
    assert pick_best_server([], {}) is None


def test_latency_ports_follow_protocol():
    assert latency_ports(make("o", protocols=("WireGuard", "OpenVPN"))) == (443, 80)
    assert latency_ports(make("p", protocols=("Outline", "PPTP"))) == (1723,)
    assert latency_ports(make("w", protocols=("WireGuard",))) == (443,)


def test_format_server_label():
    assert format_server_label(make("fr200", load=0.2, level="low"), 34.4) == "France · fr200 · 34 ms · peu chargé"
    assert format_server_label(make("de20", country="DE"), None) == "Allemagne · de20"
    assert format_server_label(make("pl1", country="PL", online=False), None) == "Pologne · pl1 · hors ligne"


def test_stale_servers_are_avoided():
    stale = Server(id="fr200", hostname="fr200.vpnbook.com", country_code="FR", protocols=("OpenVPN",), stale=True)
    busy = make("uk68", load=0.9, country="GB")
    # le serveur sans rapport récent répond vite au ping, mais il refuse les connexions VPN
    assert pick_best_server([stale, busy], {"fr200.vpnbook.com": 5, "uk68.vpnbook.com": 40}).id == "uk68"
    assert pick_best_server([stale], {"fr200.vpnbook.com": 5}).id == "fr200"  # faute de mieux
    assert format_server_label(stale, None) == "France · fr200 · sans rapport récent"
