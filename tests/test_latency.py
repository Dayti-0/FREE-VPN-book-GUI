import socket

import pytest

from vpnbook_gui import latency


@pytest.mark.parametrize(
    "output, expected",
    [
        ("Reply from 147.135.15.16: bytes=32 time=34ms TTL=55", 34.0),
        ("Réponse de 147.135.15.16 : octets=32 temps=34 ms TTL=55", 34.0),
        ("Réponse de 127.0.0.1 : octets=32 temps<1ms TTL=128", 1.0),
        ("Reply from 127.0.0.1: bytes=32 time<1ms TTL=128", 1.0),
        ("Antwort von 1.2.3.4: Bytes=32 Zeit=12ms TTL=55", 12.0),
        ("64 bytes from 1.2.3.4: icmp_seq=1 ttl=55 time=12.3 ms", 12.3),
        ("Request timed out.", None),
        ("Délai d'attente de la demande dépassé.", None),
        ("", None),
    ],
)
def test_parse_ping_output(output, expected):
    assert latency.parse_ping_output(output) == expected


def test_tcp_latency_open_port():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        value = latency.tcp_latency("127.0.0.1", port, timeout=2)
    assert value is not None and value >= 0


def test_tcp_latency_closed_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]  # port libéré à la sortie du bloc : connexion refusée
    assert latency.tcp_latency("127.0.0.1", port, timeout=1) is None


def test_tcp_latency_unresolvable_host():
    assert latency.tcp_latency("hote-inexistant.invalid", 443, timeout=1) is None


def test_measure_latency_falls_back_to_ping(monkeypatch):
    monkeypatch.setattr(latency, "_tcp_probe", lambda host, port, timeout: (None, False))
    monkeypatch.setattr(latency, "ping_latency", lambda host, timeout: 42.0)
    assert latency.measure_latency("fr200.vpnbook.com", (443, 80)) == 42.0


def test_measure_latency_uses_first_reachable_port(monkeypatch):
    calls = []

    def fake_tcp(host, port, timeout):
        calls.append(port)
        return (15.0, False) if port == 80 else (None, False)

    monkeypatch.setattr(latency, "_tcp_probe", fake_tcp)
    monkeypatch.setattr(latency, "ping_latency", lambda host, timeout: pytest.fail("ping inutile"))
    assert latency.measure_latency("fr200.vpnbook.com", (443, 80)) == 15.0
    assert calls == [443, 80]


def test_measure_many_runs_in_parallel():
    seen = {}

    def fake_measure(host, ports, timeout):
        seen[host] = ports
        return None if host == "down.vpnbook.com" else 10.0

    result = latency.measure_many(
        [("a.vpnbook.com", (443,)), ("down.vpnbook.com", (1723,))], measure=fake_measure
    )
    assert result == {"a.vpnbook.com": 10.0, "down.vpnbook.com": None}
    assert seen["down.vpnbook.com"] == (1723,)
    assert latency.measure_many([]) == {}


def test_refused_ports_skip_ping(monkeypatch):
    monkeypatch.setattr(latency, "_tcp_probe", lambda host, port, timeout: (None, True))
    monkeypatch.setattr(latency, "ping_latency", lambda host, timeout: pytest.fail("ping ne doit pas masquer le refus"))
    assert latency.measure_latency("fr200.vpnbook.com", (443, 80)) is None


def test_filtered_ports_fall_back_to_ping(monkeypatch):
    monkeypatch.setattr(latency, "_tcp_probe", lambda host, port, timeout: (None, port == 443))
    monkeypatch.setattr(latency, "ping_latency", lambda host, timeout: 33.0)
    assert latency.measure_latency("fr200.vpnbook.com", (443, 80)) == 33.0
