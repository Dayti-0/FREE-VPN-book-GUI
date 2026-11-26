"""Interface commune des moteurs de connexion VPN."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable

from vpnbook_gui.models import Credentials, Server

LogFn = Callable[[str], None]
# (état, détail) : CONNECTING, CONNECTED, RECONNECTING, DISCONNECTED
StateFn = Callable[[str, str], None]


class VPNError(Exception):
    """Échec de connexion, avec un message destiné à l'utilisateur."""

    def __init__(self, message: str, *, auth_failed: bool = False, details: str = "") -> None:
        super().__init__(message)
        self.auth_failed = auth_failed
        self.details = details.strip()

    def full_message(self) -> str:
        text = str(self)
        if self.details:
            text += f"\n\nDétails : {self.details}"
        return text


class VPNBackend(ABC):
    """Moteur de connexion pour un protocole donné."""

    protocol: str = ""
    #: L'utilisation de ce moteur nécessite-t-elle les droits administrateur ?
    requires_admin: bool = False

    def __init__(self) -> None:
        self.on_state_change: StateFn | None = None

    def _notify(self, state: str, detail: str = "") -> None:
        if self.on_state_change:
            self.on_state_change(state, detail)

    @abstractmethod
    def unavailable_reason(self) -> str | None:
        """None si le moteur est utilisable, sinon la raison (en français)."""

    @abstractmethod
    def connect(self, server: Server, credentials: Credentials, *, split_tunneling: bool, log: LogFn,
                **options) -> None:
        """Établit la connexion (bloquant). Lève :class:`VPNError` en cas d'échec."""

    @abstractmethod
    def disconnect(self, log: LogFn) -> bool:
        """Coupe la connexion. Retourne False si aucune connexion n'était active."""

    @abstractmethod
    def is_connected(self) -> bool:
        """Indique si la connexion gérée par ce moteur est établie."""

    def is_active(self) -> bool:
        """Connexion établie ou en cours de (re)connexion."""
        return self.is_connected()
