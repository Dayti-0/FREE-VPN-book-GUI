"""Connexion PPTP avec le client VPN intégré à Windows (PowerShell + rasdial).

Seuls quelques serveurs VPNBook acceptent encore le PPTP (voir la colonne
« Protocols » sur vpnbook.com) : c'était la cause principale des échecs de la v1,
qui proposait des serveurs devenus OpenVPN uniquement.
"""

from __future__ import annotations

import base64
import os
import re
import subprocess
from pathlib import Path

from vpnbook_gui import system
from vpnbook_gui.backends.base import LogFn, VPNBackend, VPNError
from vpnbook_gui.constants import PPTP_CONNECTION_NAME, PROTO_PPTP
from vpnbook_gui.models import Credentials, Server, is_valid_server_hostname

# Codes d'erreur RAS les plus fréquents avec VPNBook
RAS_ERRORS = {
    623: "La connexion VPN Windows est introuvable. Réessayez : elle sera recréée.",
    628: "Le serveur a fermé la connexion avant la fin de la négociation (serveur saturé ?). "
    "Essayez un autre serveur.",
    651: "Le périphérique de connexion a signalé une erreur. Redémarrez Windows ou essayez OpenVPN.",
    691: "Identifiant ou mot de passe refusé. VPNBook change le mot de passe toutes les une à deux "
    "semaines : cliquez sur « Récupérer » puis réessayez.",
    619: "Impossible d'établir la session : le PPTP (protocole GRE) est probablement bloqué par "
    "votre box, votre pare-feu ou votre réseau. Essayez OpenVPN.",
    720: "Échec de la négociation IP avec le serveur. Réessayez ou choisissez un autre serveur.",
    734: "Le protocole de contrôle PPP a été interrompu. Réessayez ou choisissez un autre serveur.",
    741: "Le serveur ne prend pas en charge le chiffrement demandé.",
    742: "Le serveur ne prend pas en charge le chiffrement demandé.",
    756: "Cette connexion est déjà en cours d'établissement.",
    797: "Le périphérique « WAN Miniport (PPTP) » est introuvable ou désactivé.",
    800: "Le serveur VPN est injoignable (pare-feu, serveur hors ligne ou PPTP bloqué). "
    "Essayez un autre serveur ou OpenVPN.",
    807: "La connexion a été interrompue (latence élevée ou serveur saturé). "
    "Essayez un autre serveur ou réessayez plus tard.",
    809: "La connexion entre votre ordinateur et le serveur a été bloquée (pare-feu ou NAT).",
    812: "La connexion a été refusée par la stratégie du serveur.",
    868: "Le nom du serveur n'a pas pu être résolu (problème DNS ou pas d'accès à Internet).",
}

_ERROR_CODE_RE = re.compile(r"\b([67]\d\d|8[0-6]\d)\b")


def _system32(executable: str) -> str:
    """Chemin absolu d'un outil Windows (évite de lancer un homonyme placé dans le PATH)."""
    root = os.environ.get("SystemRoot", r"C:\Windows")
    path = Path(root) / "System32" / executable
    return str(path) if path.exists() else executable


def _ps_quote(value: str) -> str:
    """Chaîne PowerShell entre apostrophes (aucune interpolation possible)."""
    return "'" + value.replace("'", "''") + "'"


def build_profile_script(name: str, hostname: str, split_tunneling: bool) -> str:
    """Script PowerShell qui crée ou met à jour la connexion PPTP Windows."""
    if not is_valid_server_hostname(hostname):
        raise VPNError(f"Nom de serveur invalide : {hostname!r}")
    split = "$true" if split_tunneling else "$false"
    return "\n".join(
        [
            "$ErrorActionPreference = 'Stop'",
            f"$name = {_ps_quote(name)}",
            f"$server = {_ps_quote(hostname)}",
            "$params = @{",
            "    Name = $name; ServerAddress = $server; TunnelType = 'Pptp'",
            "    AuthenticationMethod = 'MSChapv2'; EncryptionLevel = 'Optional'",
            f"    SplitTunneling = {split}; RememberCredential = $false; Force = $true",
            "    WarningAction = 'SilentlyContinue'",
            "}",
            "if (Get-VpnConnection -Name $name -ErrorAction SilentlyContinue) {",
            "    Set-VpnConnection @params",
            "} else {",
            "    Add-VpnConnection @params",
            "}",
        ]
    )


def parse_ras_error(output: str, returncode: int | None = None) -> tuple[int | None, str]:
    """Retourne (code d'erreur, explication en français) à partir de la sortie de rasdial."""
    code: int | None = None
    match = _ERROR_CODE_RE.search(output or "")
    if match:
        code = int(match.group(1))
    elif returncode in RAS_ERRORS:
        code = returncode
    if code in RAS_ERRORS:
        return code, f"Erreur {code} : {RAS_ERRORS[code]}"
    if code is not None:
        return code, f"Erreur {code} : échec de la connexion PPTP."
    return None, "Échec de la connexion PPTP."


def parse_rasdial_status(output: str, name: str) -> bool:
    """True si ``rasdial`` (sans argument) liste la connexion ``name`` comme active."""
    wanted = name.strip().lower()
    return any(line.strip().lower() == wanted for line in (output or "").splitlines())


class PPTPBackend(VPNBackend):
    protocol = PROTO_PPTP
    requires_admin = False

    def __init__(self, connection_name: str = PPTP_CONNECTION_NAME) -> None:
        super().__init__()
        self.connection_name = connection_name

    # -- outils système -----------------------------------------------------
    def _rasdial(self, *args: str, timeout: float = 30) -> subprocess.CompletedProcess:
        return system.run([_system32("rasdial.exe"), *args], timeout=timeout)

    def _powershell(self, script: str, timeout: float = 60) -> subprocess.CompletedProcess:
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        powershell = _system32(r"WindowsPowerShell\v1.0\powershell.exe")
        args = [powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded]
        return system.run(args, timeout=timeout)

    # -- interface VPNBackend -------------------------------------------------
    def unavailable_reason(self) -> str | None:
        if not system.IS_WINDOWS:
            return "Le PPTP utilise le client VPN intégré à Windows : il n'est disponible que sous Windows."
        return None

    def is_connected(self) -> bool:
        if not system.IS_WINDOWS:
            return False
        try:
            result = self._rasdial(timeout=15)
        except (OSError, subprocess.SubprocessError):
            return False
        return parse_rasdial_status(result.stdout, self.connection_name)

    def configured_server(self) -> str | None:
        """Adresse du serveur enregistrée dans la connexion Windows (None si inconnue)."""
        if not system.IS_WINDOWS:
            return None
        script = (f"(Get-VpnConnection -Name {_ps_quote(self.connection_name)} "
                  "-ErrorAction SilentlyContinue).ServerAddress")
        try:
            result = self._powershell(script, timeout=30)
        except (OSError, subprocess.SubprocessError):
            return None
        address = result.stdout.strip().lower()
        return address if is_valid_server_hostname(address) else None

    def connect(self, server: Server, credentials: Credentials, *, split_tunneling: bool, log: LogFn,
                **options) -> None:
        reason = self.unavailable_reason()
        if reason:
            raise VPNError(reason)
        if not server.supports(PROTO_PPTP):
            raise VPNError(f"Le serveur {server.hostname} ne propose pas le PPTP. Choisissez OpenVPN.")
        if not credentials.password:
            raise VPNError("Mot de passe manquant.")

        if self.is_connected():
            log("Déconnexion de la session PPTP existante…")
            self.disconnect(log)

        log(f"Configuration de la connexion Windows « {self.connection_name} » vers {server.hostname}…")
        try:
            result = self._powershell(build_profile_script(self.connection_name, server.hostname, split_tunneling))
        except (OSError, subprocess.SubprocessError) as exc:
            raise VPNError("Impossible de lancer PowerShell.", details=str(exc)) from exc
        if result.returncode != 0:
            raise VPNError(
                "Impossible de créer la connexion VPN dans Windows.",
                details=(result.stderr or result.stdout),
            )

        log("Connexion PPTP en cours (jusqu'à une minute)…")
        try:
            result = self._rasdial(self.connection_name, credentials.username, credentials.password, timeout=120)
        except subprocess.TimeoutExpired as exc:
            self.disconnect(log)
            raise VPNError("Le serveur PPTP ne répond pas (délai dépassé).") from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise VPNError("Impossible de lancer rasdial.", details=str(exc)) from exc
        if result.returncode != 0:
            output = f"{result.stdout}\n{result.stderr}".strip()
            code, message = parse_ras_error(output, result.returncode)
            raise VPNError(message, auth_failed=(code == 691), details=output)
        self._notify("CONNECTED", server.hostname)

    def disconnect(self, log: LogFn) -> bool:
        if not system.IS_WINDOWS:
            return False
        try:
            result = self._rasdial(self.connection_name, "/disconnect", timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:
            log(f"Échec de la déconnexion PPTP : {exc}")
            return False
        if result.returncode == 0:
            self._notify("DISCONNECTED", "")
            return True
        return False
