"""Outils communs aux tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class FakeResponse:
    def __init__(self, status_code: int = 200, text: str = "", json_data=None) -> None:
        self.status_code = status_code
        self.text = text if json_data is None else json.dumps(json_data)
        self.content = self.text.encode("utf-8")
        self._json = json_data

    def json(self):
        if self._json is None:
            return json.loads(self.text)
        return self._json


class FakeSession:
    """Remplace ``requests.Session`` : réponses prédéfinies par URL."""

    def __init__(self, responses: dict[str, FakeResponse | Exception]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, dict]] = []

    def get(self, url: str, timeout=None, **kwargs):
        self.calls.append((url, kwargs))
        response = self.responses.get(url, FakeResponse(404, "not found"))
        if isinstance(response, Exception):
            raise response
        return response


@pytest.fixture(autouse=True)
def isolated_user_dir(tmp_path, monkeypatch):
    """Les tests n'écrivent jamais dans le vrai dossier de l'utilisateur."""
    data_dir = tmp_path / "user-data"
    monkeypatch.setattr("vpnbook_gui.system.user_data_dir", lambda: data_dir)
    return data_dir
