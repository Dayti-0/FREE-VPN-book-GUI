"""Fonctions dépendantes du système : sous-processus, droits administrateur, dossiers."""

from __future__ import annotations

import ctypes
import locale
import os
import subprocess
import sys
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"
IS_MACOS = sys.platform == "darwin"

APP_DIR_NAME = "VPNBookGUI"


def creation_flags() -> int:
    """Évite l'ouverture d'une fenêtre de console pour chaque commande sous Windows."""
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WINDOWS else 0


def console_encoding() -> str:
    """Encodage de sortie des outils en ligne de commande (rasdial, ping, PowerShell).

    Sous Windows, ces outils écrivent dans la page de code OEM (cp850 en français) :
    la décoder en cp1252 donnait des accents illisibles dans la v1.
    """
    if IS_WINDOWS:
        return "oem"
    return locale.getpreferredencoding(False) or "utf-8"


def run(args: list[str], timeout: float = 60, input_text: str | None = None) -> subprocess.CompletedProcess:
    """Lance une commande sans shell (pas d'injection possible) et capture sa sortie."""
    return subprocess.run(
        args,
        input=input_text,
        capture_output=True,
        text=True,
        encoding=console_encoding(),
        errors="replace",
        timeout=timeout,
        creationflags=creation_flags(),
        check=False,
    )


def is_admin() -> bool:
    """Indique si le processus a les droits administrateur (root sous Linux/macOS)."""
    if IS_WINDOWS:
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except (AttributeError, OSError):
            return False
    return hasattr(os, "geteuid") and os.geteuid() == 0


def _without_option(args: list[str], option: str) -> list[str]:
    """Retire ``option`` et sa valeur d'une liste d'arguments."""
    result: list[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg == option:
            skip = True
        elif not arg.startswith(option + "="):
            result.append(arg)
    return result


def relaunch_as_admin(extra_args: list[str] | None = None) -> bool:
    """Relance l'application avec élévation UAC (Windows uniquement).

    ``extra_args`` (ex. ``["--connect", "fr200"]``) est ajouté à la ligne de commande.
    Retourne True si la nouvelle instance a été lancée ; l'appelant doit alors
    quitter l'instance courante.
    """
    if not IS_WINDOWS:
        return False
    args = _without_option(sys.argv[1:], "--connect") + list(extra_args or [])
    if getattr(sys, "frozen", False):  # exécutable PyInstaller
        executable = sys.executable
        params = subprocess.list2cmdline(args)
        workdir = str(Path(sys.executable).parent)
    else:
        # pythonw.exe évite d'ouvrir une console pour l'instance élevée
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        executable = str(pythonw if pythonw.exists() else sys.executable)
        params = subprocess.list2cmdline(["-m", "vpnbook_gui", *args])
        # L'instance élevée démarre dans System32 : on lui donne le dossier du projet
        workdir = str(Path(__file__).resolve().parent.parent)
    try:
        result = ctypes.windll.shell32.ShellExecuteW(None, "runas", executable, params, workdir, 1)
    except (AttributeError, OSError):
        return False
    return int(result) > 32  # > 32 = succès selon la documentation de ShellExecute


def user_data_dir() -> Path:
    """Dossier des réglages et des profils (``%APPDATA%\\VPNBookGUI`` sous Windows)."""
    if IS_WINDOWS:
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
        return base / APP_DIR_NAME
    if IS_MACOS:
        return Path.home() / "Library" / "Application Support" / APP_DIR_NAME
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "vpnbook-gui"


def open_url(url: str) -> None:
    import webbrowser

    webbrowser.open(url, new=2)
