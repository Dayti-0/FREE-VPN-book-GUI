"""Réglages persistants de l'utilisateur.

La v1 écrivait ``mdp.json`` dans le dossier courant (et ce fichier était
versionné dans le dépôt). Les réglages vont désormais dans le dossier de
l'utilisateur (``%APPDATA%\\VPNBookGUI\\settings.json`` sous Windows).
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from vpnbook_gui import system
from vpnbook_gui.constants import DEFAULT_OPENVPN_TRANSPORT, OPENVPN_TRANSPORTS, PROTO_OPENVPN, SUPPORTED_PROTOCOLS

log = logging.getLogger(__name__)

SETTINGS_FILE = "settings.json"


@dataclass
class Settings:
    protocol: str = PROTO_OPENVPN
    server_id: str = ""
    openvpn_transport: str = DEFAULT_OPENVPN_TRANSPORT
    split_tunneling: bool = False
    appearance: str = "dark"  # dark, light ou system
    # Dernier mot de passe connu, utilisé si le site est injoignable
    cached_password: str = ""
    cached_password_updated: str = ""

    @staticmethod
    def default_path() -> Path:
        return system.user_data_dir() / SETTINGS_FILE

    @classmethod
    def load(cls, path: Path | None = None) -> Settings:
        path = path or cls.default_path()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return cls()
        except (OSError, ValueError) as exc:
            log.warning("Réglages illisibles (%s), valeurs par défaut utilisées.", exc)
            return cls()
        if not isinstance(data, dict):
            return cls()
        known = {f.name: f for f in fields(cls)}
        values = {}
        for key, value in data.items():
            field = known.get(key)
            if field is not None and isinstance(value, type(getattr(cls(), key))):
                values[key] = value
        settings = cls(**values)
        settings._normalize()
        return settings

    def _normalize(self) -> None:
        if self.protocol not in SUPPORTED_PROTOCOLS:
            self.protocol = PROTO_OPENVPN
        if self.openvpn_transport not in OPENVPN_TRANSPORTS:
            self.openvpn_transport = DEFAULT_OPENVPN_TRANSPORT
        if self.appearance not in ("dark", "light", "system"):
            self.appearance = "dark"

    def save(self, path: Path | None = None) -> None:
        """Écriture atomique (fichier temporaire puis remplacement)."""
        path = path or self.default_path()
        tmp_name = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".settings-", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(asdict(self), handle, indent=2, ensure_ascii=False)
            os.replace(tmp_name, path)
            tmp_name = None
        except OSError as exc:
            log.warning("Impossible d'enregistrer les réglages : %s", exc)
        finally:
            if tmp_name:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
