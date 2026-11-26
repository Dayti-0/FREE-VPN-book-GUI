import json

from vpnbook_gui.settings import Settings


def test_defaults_when_missing(tmp_path):
    settings = Settings.load(tmp_path / "absent.json")
    assert settings == Settings()


def test_roundtrip(tmp_path):
    path = tmp_path / "sub" / "settings.json"
    Settings(protocol="PPTP", server_id="pl134", openvpn_transport="udp53", split_tunneling=True,
             appearance="light", cached_password="abc", cached_password_updated="Nov 18, 2026").save(path)
    loaded = Settings.load(path)
    assert loaded.protocol == "PPTP"
    assert loaded.server_id == "pl134"
    assert loaded.openvpn_transport == "udp53"
    assert loaded.split_tunneling is True
    assert loaded.cached_password == "abc"
    assert not list(path.parent.glob(".settings-*"))  # pas de fichier temporaire oublié


def test_corrupted_file_gives_defaults(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{ ceci n'est pas du JSON", encoding="utf-8")
    assert Settings.load(path) == Settings()
    path.write_text("[1, 2, 3]", encoding="utf-8")
    assert Settings.load(path) == Settings()


def test_invalid_values_are_ignored_or_normalized(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({
        "protocol": "WireGuard", "openvpn_transport": "tcp9999", "split_tunneling": "oui",
        "appearance": "fluo", "server_id": 42, "inconnu": True,
    }), encoding="utf-8")
    settings = Settings.load(path)
    assert settings.protocol == "OpenVPN"
    assert settings.openvpn_transport == "tcp443"
    assert settings.split_tunneling is False
    assert settings.appearance == "dark"
    assert settings.server_id == ""


def test_default_path_is_in_user_data_dir(isolated_user_dir):
    Settings(server_id="fr231").save()
    assert (isolated_user_dir / "settings.json").exists()
    assert Settings.load().server_id == "fr231"


def test_without_option_strips_connect_argument():
    from vpnbook_gui.system import _without_option

    assert _without_option(["--debug", "--connect", "fr200", "--x"], "--connect") == ["--debug", "--x"]
    assert _without_option(["--connect=fr200"], "--connect") == []
