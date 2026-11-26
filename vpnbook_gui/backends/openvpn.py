"""Connexion OpenVPN (protocole recommandé par VPNBook).

L'application télécharge le profil du serveur choisi, lance ``openvpn`` (OpenVPN
Community) et le pilote par son interface de gestion locale :
- l'interface de gestion écoute sur 127.0.0.1 et est protégée par un mot de passe
  aléatoire (fichier temporaire supprimé dès qu'OpenVPN l'a lu) ;
- les identifiants VPNBook sont transmis par l'interface de gestion (jamais
  écrits sur le disque) ;
- l'état de la connexion est suivi en temps réel (``state on``) ;
- la déconnexion se fait proprement (``signal SIGTERM``), ce qui restaure les routes.

Les informations de session sont mémorisées pour que l'application puisse se
rattacher à une connexion restée active après sa fermeture.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path

from vpnbook_gui import system
from vpnbook_gui.backends.base import LogFn, VPNBackend, VPNError
from vpnbook_gui.constants import DEFAULT_OPENVPN_TRANSPORT, PROTO_OPENVPN
from vpnbook_gui.models import Credentials, Server
from vpnbook_gui.vpnbook_client import VPNBookError, download_openvpn_config

MANAGEMENT_HOST = "127.0.0.1"
CONFIG_FILE = "vpnbook.ovpn"
LOG_FILE = "openvpn.log"
STDERR_FILE = "openvpn-stderr.log"
SESSION_FILE = "session.json"
PASSWORD_FILE = "management.pwd"
# Tentatives avant d'abandonner la connexion initiale (ensuite, OpenVPN se reconnecte seul)
MAX_INITIAL_ATTEMPTS = 3

STATE_LABELS = {
    "CONNECTING": "Démarrage…",
    "RESOLVE": "Résolution du nom du serveur…",
    "TCP_CONNECT": "Connexion TCP au serveur…",
    "WAIT": "En attente de la réponse du serveur…",
    "AUTH": "Authentification…",
    "GET_CONFIG": "Réception de la configuration…",
    "ASSIGN_IP": "Attribution de l'adresse IP…",
    "ADD_ROUTES": "Ajout des routes…",
    "CONNECTED": "Connecté",
    "RECONNECTING": "Reconnexion…",
    "EXITING": "Arrêt d'OpenVPN…",
}

# Messages du journal d'OpenVPN repris dans le journal de l'application
_INTERESTING_LOG = (
    "Initialization Sequence Completed",
    "Peer Connection Initiated",
    "AUTH_FAILED",
    "TLS Error",
    "TLS key negotiation failed",
    "Connection reset",
    "Inactivity timeout",
    "process exiting",
    "Exiting due to fatal error",
    "There are no TAP-Windows",
    "All wintun adapters",
    "Cannot open TUN/TAP",
    "route addition failed",
)

# Causes d'échec reconnaissables dans le journal d'OpenVPN -> explication
_KNOWN_FAILURES = (
    ("AUTH_FAILED", "Identifiant ou mot de passe refusé par le serveur.", True),
    ("There are no TAP-Windows", "Aucune carte réseau OpenVPN disponible : réinstallez OpenVPN "
     "(pilotes Wintun / OpenVPN Data Channel Offload).", False),
    ("Cannot open TUN/TAP", "Impossible d'ouvrir la carte réseau virtuelle d'OpenVPN "
     "(droits administrateur requis, ou carte déjà utilisée par une autre connexion).", False),
    ("route addition failed", "Impossible d'ajouter les routes : lancez l'application en administrateur.", False),
    ("Access is denied", "Accès refusé : lancez l'application en administrateur.", False),
    ("TLS key negotiation failed", "Le serveur ne répond pas sur ce port (réseau filtré ou serveur saturé). "
     "Essayez un autre port (TCP 443 / TCP 80) ou un autre serveur.", False),
    ("Cannot resolve host address", "Le nom du serveur n'a pas pu être résolu (DNS ou pas d'accès à Internet).", False),
    ("Options error", "OpenVPN a refusé la configuration (version d'OpenVPN trop ancienne ?).", False),
)


def find_openvpn() -> str | None:
    """Chemin de l'exécutable ``openvpn`` (OpenVPN Community), ou None."""
    found = shutil.which("openvpn")
    if found:
        return found
    candidates: list[str] = []
    if system.IS_WINDOWS:
        try:
            import winreg

            for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                try:
                    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\OpenVPN", 0,
                                        winreg.KEY_READ | view) as key:
                        for value_name in ("exe_path", ""):
                            try:
                                value, _type = winreg.QueryValueEx(key, value_name)
                            except OSError:
                                continue
                            if isinstance(value, str) and value:
                                if value.lower().endswith(".exe"):
                                    candidates.append(value)
                                else:
                                    candidates.append(os.path.join(value, "bin", "openvpn.exe"))
                except OSError:
                    continue
        except ImportError:  # pragma: no cover - uniquement hors Windows
            pass
        for env in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
            base = os.environ.get(env)
            if base:
                candidates.append(os.path.join(base, "OpenVPN", "bin", "openvpn.exe"))
    else:
        candidates += ["/usr/sbin/openvpn", "/usr/local/sbin/openvpn", "/opt/homebrew/sbin/openvpn"]
    return next((c for c in candidates if os.path.isfile(c)), None)


def prepare_config(config_text: str, split_tunneling: bool) -> str:
    """Adapte le profil VPNBook avant de le passer à OpenVPN.

    - ``redirect-gateway`` devient ``redirect-gateway def1`` (routes 0/1 et 128/1 :
      la route par défaut d'origine n'est jamais supprimée, même en cas de plantage) ;
    - en split tunneling, la redirection de tout le trafic est retirée.
    """
    output: list[str] = []
    inline = False
    for line in config_text.splitlines():
        stripped = line.strip()
        if re.match(r"^<[a-z0-9-]+>$", stripped, re.IGNORECASE):
            inline = True
        elif re.match(r"^</[a-z0-9-]+>$", stripped, re.IGNORECASE):
            inline = False
        elif not inline and stripped.split()[:1] == ["redirect-gateway"]:
            if split_tunneling:
                continue
            flags = stripped.split()[1:]
            if "def1" not in flags:
                flags.insert(0, "def1")
            line = " ".join(["redirect-gateway", *flags])
        output.append(line)
    if split_tunneling:
        output.append('pull-filter ignore "redirect-gateway"')
    return "\n".join(output) + "\n"


def _mgmt_quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((MANAGEMENT_HOST, 0))
        return sock.getsockname()[1]


class ManagementClient:
    """Client de l'interface de gestion d'OpenVPN (protocole texte ligne à ligne).

    Les commandes partent une par une : la suivante n'est envoyée qu'après la
    réponse (« SUCCESS: », « ERROR: » ou « END ») de la précédente, comme le fait
    OpenVPN GUI. OpenVPN 2.7 sous Windows traite mal plusieurs commandes reçues
    d'un coup (la première est exécutée deux fois, la seconde perdue).
    """

    RESPONSE_TIMEOUT = 10.0

    def __init__(self, sock: socket.socket, pending: bytes, on_line: Callable[[str], None],
                 on_close: Callable[[], None]) -> None:
        self._sock = sock
        self._pending = pending
        self._on_line = on_line
        self._on_close = on_close
        self._commands: queue.Queue[str | None] = queue.Queue()
        self._responses: queue.Queue[str] = queue.Queue()
        self.closed = threading.Event()
        self._reader_thread = threading.Thread(target=self._reader, name="openvpn-management", daemon=True)
        self._writer_thread = threading.Thread(target=self._writer, name="openvpn-management-cmd", daemon=True)

    @classmethod
    def open(cls, port: int, password: str, on_line: Callable[[str], None], on_close: Callable[[], None],
             timeout: float = 5.0) -> ManagementClient:
        """Connexion et authentification. Appeler ensuite :meth:`start`."""
        sock = socket.create_connection((MANAGEMENT_HOST, port), timeout=timeout)
        try:
            buffer = b""
            while b"ENTER PASSWORD:" not in buffer:
                chunk = sock.recv(4096)
                if not chunk:
                    raise ConnectionError("interface de gestion fermée")
                buffer += chunk
            buffer = buffer.split(b"ENTER PASSWORD:", 1)[1]
            sock.sendall(password.encode("utf-8") + b"\n")
            while b"\n" not in buffer:
                chunk = sock.recv(4096)
                if not chunk:
                    raise ConnectionError("interface de gestion fermée")
                buffer += chunk
            answer, buffer = buffer.split(b"\n", 1)
            if not answer.strip().startswith(b"SUCCESS"):
                raise PermissionError("mot de passe de l'interface de gestion refusé")
            sock.settimeout(None)
        except BaseException:
            sock.close()
            raise
        return cls(sock, buffer, on_line, on_close)

    def start(self) -> None:
        """Démarre la lecture des messages et l'envoi des commandes."""
        self._reader_thread.start()
        self._writer_thread.start()

    def _dispatch(self, line: str) -> None:
        try:
            self._on_line(line)
        except Exception:
            logging.getLogger(__name__).debug("Ligne de gestion non traitée", exc_info=True)

    def _reader(self) -> None:
        buffer = self._pending
        try:
            while True:
                while b"\n" in buffer:
                    raw, buffer = buffer.split(b"\n", 1)
                    line = raw.decode("utf-8", "replace").rstrip("\r")
                    if line.startswith(("SUCCESS:", "ERROR:")) or line == "END":
                        self._responses.put(line)
                    self._dispatch(line)
                chunk = self._sock.recv(4096)
                if not chunk:
                    break
                buffer += chunk
        except OSError:
            pass
        finally:
            self.closed.set()
            self._commands.put(None)  # réveille le thread d'envoi
            self._on_close()

    def _writer(self) -> None:
        while not self.closed.is_set():
            command = self._commands.get()
            if command is None or self.closed.is_set():
                break
            while not self._responses.empty():  # réponses orphelines : ne pas les attribuer à cette commande
                self._responses.get_nowait()
            try:
                self._sock.sendall(command.encode("utf-8") + b"\n")
            except OSError:
                break
            try:
                self._responses.get(timeout=self.RESPONSE_TIMEOUT)
            except queue.Empty:
                logging.getLogger(__name__).debug("Pas de réponse d'OpenVPN à %r", command.split()[0])

    def send(self, command: str) -> None:
        """Met une commande en file d'attente (non bloquant, utilisable depuis tout thread)."""
        if not self.closed.is_set():
            self._commands.put(command)

    def close(self) -> None:
        self.closed.set()
        self._commands.put(None)
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._sock.close()


class OpenVPNBackend(VPNBackend):
    protocol = PROTO_OPENVPN
    requires_admin = True

    def __init__(self, command: list[str] | None = None, workdir: Path | None = None,
                 connect_timeout: float = 50.0) -> None:
        super().__init__()
        self._command = command  # ex. [chemin/openvpn.exe] (paramétrable pour les tests)
        self.workdir = workdir or (system.user_data_dir() / "openvpn")
        self.connect_timeout = connect_timeout
        self._cond = threading.Condition()
        self._proc: subprocess.Popen | None = None
        self._mgmt: ManagementClient | None = None
        self._credentials: Credentials | None = None
        self._log: LogFn = lambda _msg: None
        self._state = "DISCONNECTED"
        self._vpn_ip = ""
        self._failure: VPNError | None = None
        self._user_stop = False
        self._detached = False
        self._connected_once = False
        self._hold_released = False
        self._attempts = 0
        self._recent_log: deque[str] = deque(maxlen=40)
        self.session: dict = {}

    # -- informations ---------------------------------------------------------
    def command(self) -> list[str] | None:
        if self._command:
            return list(self._command)
        exe = find_openvpn()
        return [exe] if exe else None

    def unavailable_reason(self) -> str | None:
        if not self.command():
            return ("OpenVPN n'est pas installé. Installez « OpenVPN Community » (gratuit) depuis "
                    "openvpn.net, puis relancez l'application.")
        return None

    @property
    def state(self) -> str:
        return self._state

    @property
    def vpn_ip(self) -> str:
        return self._vpn_ip

    def is_connected(self) -> bool:
        with self._cond:
            return self._state == "CONNECTED" and self._alive()

    def is_active(self) -> bool:
        with self._cond:
            return self._state != "DISCONNECTED" and self._alive()

    def _alive(self) -> bool:
        if self._proc is not None:
            return self._proc.poll() is None
        return self._mgmt is not None and not self._mgmt.closed.is_set()

    # -- traitement des messages de l'interface de gestion -----------------------
    def _handle_line(self, line: str) -> None:
        if line.startswith(">STATE:"):
            self._handle_state(line[len(">STATE:"):].split(","))
        elif re.match(r"^\d+,[A-Z_]+,", line):  # réponse à la commande « state »
            self._handle_state(line.split(","))
        elif line.startswith(">PASSWORD:"):
            payload = line[len(">PASSWORD:"):]
            if payload.startswith("Need 'Auth'"):
                self._send_credentials()
            elif payload.startswith("Verification Failed"):
                self._fail(VPNError("Identifiant ou mot de passe refusé par le serveur OpenVPN.", auth_failed=True))
        elif line.startswith(">HOLD:"):
            self._release_hold()
        elif line.startswith(">LOG:"):
            parts = line[len(">LOG:"):].split(",", 2)
            if len(parts) == 3:
                self._handle_log(parts[1], parts[2])
        elif line.startswith(">FATAL:"):
            message = line[len(">FATAL:"):]
            self._remember(message)
            self._fail(self._explain_failure(f"OpenVPN s'est arrêté : {message}"))

    def _handle_state(self, fields: list[str]) -> None:
        if len(fields) < 2:
            return
        state, detail = fields[1], (fields[2] if len(fields) > 2 else "")
        local_ip = fields[3] if len(fields) > 3 else ""
        with self._cond:
            previous = self._state
            self._state = state
            if local_ip:
                self._vpn_ip = local_ip
            if state == "CONNECTED":
                self._connected_once = True
            elif state == "RECONNECTING" and not self._connected_once:
                self._attempts += 1
            attempts, connected_once = self._attempts, self._connected_once
            self._cond.notify_all()
        if state == previous:
            return
        label = STATE_LABELS.get(state, state)
        if state == "CONNECTED":
            self._log(f"OpenVPN : connecté (IP dans le VPN : {self._vpn_ip or 'inconnue'}).")
            self._notify("CONNECTED", self._vpn_ip)
        elif state == "RECONNECTING" and not connected_once:
            if attempts >= MAX_INITIAL_ATTEMPTS:
                self._fail(self._explain_failure(
                    f"Le serveur ne répond pas ({attempts} tentatives, dernière erreur : {detail or 'inconnue'}). "
                    "Essayez un autre port ou un autre serveur."))
            else:
                self._log(f"OpenVPN : échec de la tentative {attempts} ({detail or 'raison inconnue'}), nouvel essai…")
        elif state == "RECONNECTING":
            self._log(f"OpenVPN : reconnexion ({detail or 'raison inconnue'})…")
            self._notify("RECONNECTING", detail)
        elif state == "EXITING":
            if not self._user_stop:
                self._log(f"OpenVPN : arrêt ({detail or 'raison inconnue'}).")
        else:
            self._log(f"OpenVPN : {label}")

    def _remember(self, message: str) -> None:
        with self._cond:
            self._recent_log.append(message)

    def _handle_log(self, flags: str, message: str) -> None:
        self._remember(message)
        if "F" in flags or "N" in flags or any(key in message for key in _INTERESTING_LOG):
            self._log(f"[openvpn] {message}")
        if "AUTH_FAILED" in message:
            self._fail(VPNError("Identifiant ou mot de passe refusé par le serveur OpenVPN.", auth_failed=True))

    def _send(self, command: str) -> None:
        mgmt = self._mgmt
        if mgmt is not None:
            try:
                mgmt.send(command)
            except OSError:
                pass

    def _release_hold(self) -> None:
        """Lance OpenVPN (démarré en attente avec --management-hold), une seule fois.

        « hold off » d'abord : sinon OpenVPN attendrait l'application à chaque
        reconnexion, et un « hold release » immédiat supprimerait ses pauses
        entre deux tentatives.
        """
        with self._cond:
            if self._hold_released:
                return
            self._hold_released = True
        self._send("hold off")
        self._send("hold release")

    def _send_credentials(self) -> None:
        creds = self._credentials
        if creds is None:
            self._send('auth-retry none')
            self._fail(VPNError("OpenVPN demande des identifiants, mais aucun n'est disponible."))
            return
        self._send(f'username "Auth" {_mgmt_quote(creds.username)}')
        self._send(f'password "Auth" {_mgmt_quote(creds.password)}')

    def _fail(self, error: VPNError) -> None:
        with self._cond:
            if self._failure is None:
                self._failure = error
            self._cond.notify_all()

    def _on_management_closed(self) -> None:
        with self._cond:
            self._cond.notify_all()
            if self._detached or self._proc is not None:
                return  # processus lancé par nous : c'est _watch_process qui conclut
        self._finish()  # session rattachée : la fermeture du socket = fin d'OpenVPN

    def _watch_process(self, proc: subprocess.Popen) -> None:
        proc.wait()
        with self._cond:
            ours = self._proc is proc
            self._cond.notify_all()
        if ours:
            self._finish()

    def _finish(self) -> None:
        """Fin de la connexion (arrêt demandé ou inattendu). Idempotent."""
        with self._cond:
            if self._state == "DISCONNECTED" or self._detached:
                return
            self._state = "DISCONNECTED"
            user_stop, was_connected = self._user_stop, self._connected_once
            mgmt, self._mgmt, self._proc = self._mgmt, None, None
            if mgmt is not None:
                mgmt.close()
            self._clear_session()
            self._cond.notify_all()
        if was_connected and not user_stop:
            self._log("OpenVPN : la connexion a été perdue.")
        self._notify("DISCONNECTED", "" if user_stop else "connexion perdue")

    # -- connexion ------------------------------------------------------------
    def connect(self, server: Server, credentials: Credentials, *, split_tunneling: bool, log: LogFn,
                transport: str = DEFAULT_OPENVPN_TRANSPORT, config_text: str | None = None,
                session=None, **options) -> None:
        reason = self.unavailable_reason()
        if reason:
            raise VPNError(reason)
        if not server.supports(PROTO_OPENVPN):
            raise VPNError(f"Le serveur {server.hostname} ne propose pas OpenVPN. Choisissez le PPTP.")
        if not credentials.password:
            raise VPNError("Mot de passe manquant.")
        if self._alive():
            log("Arrêt de la connexion OpenVPN existante…")
            self.disconnect(log)

        if config_text is None:
            log(f"Téléchargement du profil OpenVPN ({server.hostname}, {transport})…")
            try:
                config_text, warnings = download_openvpn_config(server.hostname, transport, session=session)
            except VPNBookError as exc:
                raise VPNError("Impossible de télécharger le profil OpenVPN.", details=str(exc)) from exc
            for warning in warnings:
                log(f"Avertissement : {warning}")

        self.workdir.mkdir(parents=True, exist_ok=True)
        config_path = self.workdir / CONFIG_FILE
        config_path.write_text(prepare_config(config_text, split_tunneling), encoding="utf-8")

        port = _free_port()
        password = secrets.token_urlsafe(24)
        password_path = self.workdir / PASSWORD_FILE
        self._write_private(password_path, password + "\n")
        args = [
            *self.command(),
            "--config", str(config_path),
            "--log", str(self.workdir / LOG_FILE),
            "--management", MANAGEMENT_HOST, str(port), str(password_path),
            "--management-hold",
            "--management-query-passwords",
            "--auth-retry", "none",
            "--server-poll-timeout", "20",
            "--verb", "3",
        ]

        with self._cond:
            self._state = "CONNECTING"
            self._vpn_ip = ""
            self._failure = None
            self._user_stop = False
            self._detached = False
            self._connected_once = False
            self._hold_released = False
            self._attempts = 0
            self._credentials = credentials
            self._log = log
            self._recent_log.clear()

        log("Démarrage d'OpenVPN…")
        stderr_path = self.workdir / STDERR_FILE
        try:
            with open(stderr_path, "w", encoding="utf-8") as stderr_file:
                proc = subprocess.Popen(
                    args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=stderr_file,
                    cwd=str(self.workdir), creationflags=system.creation_flags(),
                )
        except OSError as exc:
            self._state = "DISCONNECTED"
            self._remove(password_path)
            raise VPNError("Impossible de lancer OpenVPN.", details=str(exc)) from exc
        self._proc = proc
        threading.Thread(target=self._watch_process, args=(proc,), name="openvpn-process", daemon=True).start()

        try:
            try:
                client = self._open_management(proc, port, password)
            finally:
                self._remove(password_path)  # OpenVPN l'a lu au démarrage
            # _mgmt doit être en place avant la lecture des messages (sinon la réponse
            # au « >HOLD: » envoyé dès la connexion serait perdue)
            self._mgmt = client
            client.start()
            self._send("state on")
            self._send("log on")
            self._release_hold()
            self._save_session(proc.pid, port, password, server, transport)
            self._wait_connected()
        except VPNError:
            self._stop_process(proc)
            raise
        log(f"Journal complet d'OpenVPN : {self.workdir / LOG_FILE}")

    def _open_management(self, proc: subprocess.Popen, port: int, password: str) -> ManagementClient:
        deadline = time.monotonic() + 15
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise self._explain_failure("OpenVPN s'est arrêté au démarrage.")
            try:
                return ManagementClient.open(port, password, self._handle_line, self._on_management_closed)
            except (OSError, PermissionError) as exc:
                last_error = exc
                time.sleep(0.2)
        raise VPNError("OpenVPN ne répond pas sur son interface de gestion.", details=str(last_error or ""))

    def _wait_connected(self) -> None:
        deadline = time.monotonic() + self.connect_timeout
        with self._cond:
            while True:
                if self._failure is not None:
                    raise self._failure
                if self._state == "CONNECTED":
                    return
                if not self._alive():
                    raise self._explain_failure("OpenVPN s'est arrêté avant d'établir la connexion.")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise self._explain_failure(
                        f"Délai dépassé : pas de connexion après {int(self.connect_timeout)} secondes.")
                self._cond.wait(min(remaining, 0.5))

    def _explain_failure(self, default: str) -> VPNError:
        with self._cond:
            lines = list(self._recent_log)
        lines += self._read_tail(self.workdir / STDERR_FILE)
        lines += self._read_tail(self.workdir / LOG_FILE)
        text = "\n".join(lines)
        for marker, message, auth in _KNOWN_FAILURES:
            if marker in text:
                return VPNError(message, auth_failed=auth, details="\n".join(lines[-8:]))
        return VPNError(default, details="\n".join(lines[-8:]))

    @staticmethod
    def _write_private(path: Path, content: str) -> None:
        """Écrit un fichier lisible uniquement par l'utilisateur courant."""
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0)
        fd = os.open(path, flags, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(content.encode("utf-8"))

    @staticmethod
    def _remove(path: Path) -> None:
        try:
            path.unlink()
        except OSError:
            pass

    @staticmethod
    def _read_tail(path: Path, count: int = 15) -> list[str]:
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                return [line.rstrip() for line in deque(handle, maxlen=count) if line.strip()]
        except OSError:
            return []

    # -- déconnexion ----------------------------------------------------------
    def disconnect(self, log: LogFn) -> bool:
        with self._cond:
            proc, mgmt = self._proc, self._mgmt
            if proc is None and mgmt is None:
                return False
            self._user_stop = True
        log("Arrêt d'OpenVPN…")
        if proc is not None:
            self._stop_process(proc)
        else:
            self._send("signal SIGTERM")
            if mgmt is not None and not mgmt.closed.wait(15):
                log("OpenVPN ne s'est pas arrêté : fermez-le depuis le gestionnaire des tâches.")
                return False
        self._finish()
        return True

    def _stop_process(self, proc: subprocess.Popen) -> None:
        self._user_stop = True
        if self._mgmt is not None:
            self._send("signal SIGTERM")  # arrêt propre : OpenVPN retire ses routes
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                pass
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        self._finish()

    # -- session persistante --------------------------------------------------
    def _session_path(self) -> Path:
        return self.workdir / SESSION_FILE

    def _save_session(self, pid: int, port: int, password: str, server: Server, transport: str) -> None:
        self.session = {"pid": pid, "port": port, "password": password, "server_id": server.id,
                        "hostname": server.hostname, "transport": transport, "started": int(time.time())}
        try:
            self._write_private(self._session_path(), json.dumps(self.session))
        except OSError:
            pass

    def _clear_session(self) -> None:
        self.session = {}
        try:
            self._session_path().unlink()
        except OSError:
            pass

    def reattach(self, log: LogFn) -> bool:
        """Se rattache à une connexion OpenVPN lancée par une instance précédente."""
        try:
            data = json.loads(self._session_path().read_text(encoding="utf-8"))
            port, password = int(data["port"]), str(data["password"])
        except (OSError, ValueError, KeyError, TypeError):
            return False
        with self._cond:
            self._log = log
            self._user_stop = False
            self._detached = False
            self._connected_once = True  # déjà établie : OpenVPN gère seul les reconnexions
            self._hold_released = True
            self._failure = None
            self._state = "CONNECTING"
        try:
            client = ManagementClient.open(port, password, self._handle_line, self._on_management_closed,
                                           timeout=2.0)
        except (OSError, PermissionError):
            self._state = "DISCONNECTED"
            self._clear_session()
            return False
        self._mgmt = client
        client.start()
        self.session = data
        self._send("state on")
        self._send("log on")
        self._send("state")
        deadline = time.monotonic() + 3
        with self._cond:
            while self._state == "CONNECTING" and time.monotonic() < deadline and self._alive():
                self._cond.wait(0.2)
        return self._alive()

    def detach(self) -> None:
        """Ferme l'interface de gestion en laissant OpenVPN connecté (session conservée)."""
        with self._cond:
            self._detached = True
            mgmt, self._mgmt, self._proc = self._mgmt, None, None
            self._state = "DISCONNECTED"
        if mgmt is not None:
            mgmt.close()
