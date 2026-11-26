"""Fenêtre principale (CustomTkinter).

Règle d'or : Tkinter n'est pas thread-safe. Les opérations longues (réseau,
connexion VPN) tournent dans des threads qui ne touchent jamais aux widgets ;
ils déposent des fonctions dans une file que le thread principal exécute.
"""

from __future__ import annotations

import argparse
import logging
import queue
import sys
import threading
import tkinter as tk
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from vpnbook_gui import APP_NAME, __version__, latency, system
from vpnbook_gui.ascii_art import ASCII_LOGOS
from vpnbook_gui.backends import OpenVPNBackend, PPTPBackend, VPNBackend, VPNError
from vpnbook_gui.constants import (
    DEFAULT_OPENVPN_TRANSPORT,
    DEFAULT_USERNAME,
    FREEVPN_URL,
    OPENVPN_DOWNLOAD_URL,
    OPENVPN_TRANSPORTS,
    PROTO_OPENVPN,
    PROTO_PPTP,
    SUPPORTED_PROTOCOLS,
)
from vpnbook_gui.models import Credentials, Server, ServerList
from vpnbook_gui.selection import format_server_label, latency_ports, pick_best_server
from vpnbook_gui.settings import Settings
from vpnbook_gui.vpnbook_client import VPNBookError, fetch_credentials, fetch_servers

log = logging.getLogger(__name__)

# Couleurs (mode clair, mode sombre)
COLORS = {
    "green": ("#1f9d74", "#4ecca3"),
    "green_hover": ("#18805e", "#3ba583"),
    "green_text": ("#ffffff", "#0b1f17"),
    "red": ("#d63b55", "#e94560"),
    "red_hover": ("#b32f46", "#c73e54"),
    "orange": ("#d98b12", "#f0a640"),
    "blue": ("#2d5aa0", "#0f3460"),
    "blue_hover": ("#24497f", "#1e5f74"),
    "muted": ("#5f6368", "#a0a0a0"),
}
# Couleurs des lignes du journal (lisibles sur fond clair comme sombre)
LOG_COLORS = {"time": "#8a8a8a", "error": "#e05260", "success": "#22a06b", "warning": "#d98b12",
              "muted": "#8a8a8a", "ascii": "#22a06b"}
MONO_FONT = "Consolas" if system.IS_WINDOWS else ("Menlo" if system.IS_MACOS else "DejaVu Sans Mono")
APPEARANCES = {"Sombre": "dark", "Clair": "light", "Système": "system"}
SOURCE_LABELS = {"api": "site VPNBook", "page": "page du site VPNBook",
                 "secours": "liste intégrée, site injoignable"}
MONITOR_INTERVAL_MS = 5000
NO_SERVER = "Aucun serveur disponible"


class _GuiLogHandler(logging.Handler):
    """Affiche les avertissements internes dans le journal de l'application."""

    def __init__(self, app: App) -> None:
        super().__init__(logging.WARNING)
        self.app = app

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.app.log(record.getMessage(), "warning")
        except Exception:  # noqa: BLE001 - un journal ne doit jamais faire planter l'application
            self.handleError(record)


class App(ctk.CTk):
    """Fenêtre principale de VPNBook GUI."""

    def __init__(self, settings: Settings | None = None, *, autostart: bool = True,
                 backends: dict[str, VPNBackend] | None = None, autoconnect: str = "") -> None:
        self.settings = settings or Settings.load()
        ctk.set_appearance_mode(self.settings.appearance)
        ctk.set_default_color_theme("blue")
        super().__init__()

        self.title(f"{APP_NAME} {__version__}")
        self.geometry("1100x680")
        self.minsize(980, 640)

        self._ui_queue: queue.Queue[Callable[[], None]] = queue.Queue()
        self._closing = False
        self.busy = False
        self._cancel_requested = False
        self._monitor_scheduled = False
        self._monitor_running = False
        self._password_visible = False
        self.server_list = ServerList(source="")
        self.latencies: dict[str, float | None] = {}
        self._label_to_server: dict[str, Server] = {}
        self._selected_server_id = self.settings.server_id
        # Tant que l'utilisateur n'a pas choisi de serveur, on présélectionne le meilleur
        self._user_picked_server = bool(self.settings.server_id)
        self._pending_active_id = ""
        # Connexion OpenVPN à lancer dès que possible (instance relancée en administrateur)
        self._autoconnect_id = autoconnect
        self._credentials_checked = False
        #: (protocole, serveur) de la connexion active, ou None
        self.active: tuple[str, Server | None] | None = None

        self.backends: dict[str, VPNBackend] = backends or {
            PROTO_OPENVPN: OpenVPNBackend(),
            PROTO_PPTP: PPTPBackend(),
        }
        for proto, backend in self.backends.items():
            backend.on_state_change = (
                lambda state, detail, p=proto: self.post(lambda: self._on_backend_state(p, state, detail))
            )

        self.protocol_var = ctk.StringVar(value=self.settings.protocol)
        self.server_var = ctk.StringVar(value="Chargement…")
        self.transport_var = ctk.StringVar(value=OPENVPN_TRANSPORTS[self.settings.openvpn_transport])
        self.split_var = ctk.BooleanVar(value=self.settings.split_tunneling)

        self._build_ui()
        self._gui_log_handler = _GuiLogHandler(self)
        logging.getLogger("vpnbook_gui").addHandler(self._gui_log_handler)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(50, self._pump_ui_queue)
        if autostart:
            self.after(150, self._startup)

    # ===================================================================== #
    # Construction de l'interface
    # ===================================================================== #
    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=0, minsize=520)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(1, weight=1)
        self._build_header()
        left = ctk.CTkFrame(self, fg_color="transparent")
        left.grid(row=1, column=0, sticky="nsew", padx=(20, 10), pady=(0, 20))
        left.grid_columnconfigure(0, weight=1)
        self._build_server_card(left)
        self._build_auth_card(left)
        self._build_actions(left)
        self._build_log_card()
        self._update_protocol_widgets()

    @staticmethod
    def _font(size: int = 13, weight: str = "normal", family: str | None = None) -> ctk.CTkFont:
        return ctk.CTkFont(family=family, size=size, weight=weight) if family else ctk.CTkFont(size=size, weight=weight)

    def _button(self, master, text: str, command: Callable, width: int = 96, height: int = 30,
                color: str = "blue", **kwargs) -> ctk.CTkButton:
        return ctk.CTkButton(master, text=text, command=command, width=width, height=height,
                             fg_color=COLORS[color], hover_color=COLORS[f"{color}_hover"], **kwargs)

    def _build_header(self) -> None:
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, columnspan=2, sticky="ew", padx=20, pady=(16, 12))
        header.grid_columnconfigure(1, weight=1)

        titles = ctk.CTkFrame(header, fg_color="transparent")
        titles.grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(titles, text="VPNBook", font=self._font(28, "bold"), text_color=COLORS["green"]).pack(anchor="w")
        ctk.CTkLabel(titles, text="Client VPN gratuit · OpenVPN et PPTP", font=self._font(13),
                     text_color=COLORS["muted"]).pack(anchor="w")

        status = ctk.CTkFrame(header, corner_radius=18)
        status.grid(row=0, column=2, sticky="e")
        self.status_dot = ctk.CTkLabel(status, text="●", font=self._font(18), text_color=COLORS["red"])
        self.status_dot.pack(side="left", padx=(14, 6), pady=6)
        self.status_label = ctk.CTkLabel(status, text="Déconnecté", font=self._font(14, "bold"))
        self.status_label.pack(side="left", padx=(0, 16), pady=6)

        self.appearance_menu = ctk.CTkOptionMenu(header, values=list(APPEARANCES), width=110,
                                                 command=self._on_appearance_change)
        self.appearance_menu.set(next(k for k, v in APPEARANCES.items() if v == self.settings.appearance))
        self.appearance_menu.grid(row=0, column=3, sticky="e", padx=(12, 0))

    def _card(self, parent, row: int, title: str) -> ctk.CTkFrame:
        card = ctk.CTkFrame(parent, corner_radius=14)
        card.grid(row=row, column=0, sticky="ew", pady=(0, 12))
        card.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(card, text=title, font=self._font(16, "bold")).grid(
            row=0, column=0, columnspan=4, sticky="w", padx=16, pady=(12, 6))
        return card

    def _info_label(self, master) -> ctk.CTkLabel:
        return ctk.CTkLabel(master, text="", text_color=COLORS["muted"], font=self._font(12),
                            justify="left", anchor="w", wraplength=470)

    def _build_server_card(self, parent) -> None:
        card = self._card(parent, 0, "Serveur")
        ctk.CTkLabel(card, text="Protocole").grid(row=1, column=0, sticky="w", padx=(16, 10), pady=4)
        self.protocol_button = ctk.CTkSegmentedButton(card, values=list(SUPPORTED_PROTOCOLS),
                                                      variable=self.protocol_var, command=self._on_protocol_change)
        self.protocol_button.grid(row=1, column=1, columnspan=2, sticky="ew", padx=(0, 16), pady=4)

        ctk.CTkLabel(card, text="Serveur").grid(row=2, column=0, sticky="w", padx=(16, 10), pady=4)
        self.server_menu = ctk.CTkOptionMenu(card, variable=self.server_var, values=["Chargement…"],
                                             dynamic_resizing=False, command=self._on_server_change)
        self.server_menu.grid(row=2, column=1, sticky="ew", pady=4)
        self.refresh_button = self._button(card, "Actualiser", self._refresh_servers, width=90, height=28)
        self.refresh_button.grid(row=2, column=2, padx=(8, 16), pady=4)

        self.transport_label = ctk.CTkLabel(card, text="Port")
        self.transport_label.grid(row=3, column=0, sticky="w", padx=(16, 10), pady=4)
        self.transport_menu = ctk.CTkOptionMenu(card, variable=self.transport_var,
                                                values=list(OPENVPN_TRANSPORTS.values()), dynamic_resizing=False,
                                                command=lambda _value: self._save_settings())
        self.transport_menu.grid(row=3, column=1, columnspan=2, sticky="ew", padx=(0, 16), pady=4)

        self.split_checkbox = ctk.CTkCheckBox(
            card, text="Split tunneling : seul le trafic du réseau VPN passe par le tunnel",
            variable=self.split_var, command=self._save_settings, checkbox_width=20, checkbox_height=20,
            font=self._font(12))
        self.split_checkbox.grid(row=4, column=0, columnspan=3, sticky="w", padx=16, pady=(8, 2))

        self.server_info = self._info_label(card)
        self.server_info.configure(text="Chargement de la liste des serveurs…")
        self.server_info.grid(row=5, column=0, columnspan=3, sticky="ew", padx=16, pady=(4, 12))

    def _build_auth_card(self, parent) -> None:
        card = self._card(parent, 1, "Identifiants VPNBook")
        ctk.CTkLabel(card, text="Identifiant").grid(row=1, column=0, sticky="w", padx=(16, 10), pady=4)
        self.username_entry = ctk.CTkEntry(card)
        self.username_entry.insert(0, DEFAULT_USERNAME)
        self.username_entry.configure(state="readonly")
        self.username_entry.grid(row=1, column=1, columnspan=3, sticky="ew", padx=(0, 16), pady=4)

        ctk.CTkLabel(card, text="Mot de passe").grid(row=2, column=0, sticky="w", padx=(16, 10), pady=4)
        self.password_entry = ctk.CTkEntry(card, show="●")
        self.password_entry.grid(row=2, column=1, sticky="ew", pady=4)
        self.show_button = self._button(card, "Afficher", self._toggle_password, width=78, height=28)
        self.show_button.grid(row=2, column=2, padx=(8, 0), pady=4)
        self.fetch_button = self._button(card, "Récupérer", self._fetch_password, width=90, height=28)
        self.fetch_button.grid(row=2, column=3, padx=(8, 16), pady=4)

        self.password_info = self._info_label(card)
        self.password_info.grid(row=3, column=0, columnspan=4, sticky="ew", padx=16, pady=(2, 12))

    def _build_actions(self, parent) -> None:
        frame = ctk.CTkFrame(parent, corner_radius=14)
        frame.grid(row=2, column=0, sticky="ew")
        frame.grid_columnconfigure((0, 1, 2), weight=1, uniform="actions")
        self.connect_button = self._button(frame, "Se connecter", self._on_connect_clicked, height=42,
                                           color="green", text_color=COLORS["green_text"],
                                           font=self._font(14, "bold"))
        self.connect_button.grid(row=0, column=0, sticky="ew", padx=(16, 6), pady=(14, 8))
        self.best_button = self._button(frame, "Meilleur serveur", self._on_best_clicked, height=42,
                                        font=self._font(14, "bold"))
        self.best_button.grid(row=0, column=1, sticky="ew", padx=6, pady=(14, 8))
        self.disconnect_button = self._button(frame, "Se déconnecter", self._on_disconnect_clicked, height=42,
                                              color="red", font=self._font(14, "bold"))
        self.disconnect_button.grid(row=0, column=2, sticky="ew", padx=(6, 16), pady=(14, 8))

        self.progress = ctk.CTkProgressBar(frame, height=6)
        self.progress.configure(progress_color=self.progress.cget("fg_color"))
        self.progress.grid(row=1, column=0, columnspan=3, sticky="ew", padx=16, pady=(0, 6))
        self.progress.set(0)
        self.latency_label = ctk.CTkLabel(frame, text="Latence : —", text_color=COLORS["muted"], font=self._font(12))
        self.latency_label.grid(row=2, column=0, columnspan=3, sticky="w", padx=16, pady=(0, 10))

    def _build_log_card(self) -> None:
        card = ctk.CTkFrame(self, corner_radius=14)
        card.grid(row=1, column=1, sticky="nsew", padx=(10, 20), pady=(0, 20))
        card.grid_columnconfigure(0, weight=1)
        card.grid_rowconfigure(1, weight=1)

        head = ctk.CTkFrame(card, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 8))
        head.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(head, text="Journal d'activité", font=self._font(16, "bold")).grid(row=0, column=0, sticky="w")
        for column, (text, command) in enumerate(
            (("Copier", self._copy_log), ("Enregistrer…", self._save_log), ("Effacer", self._clear_log)), start=1
        ):
            self._button(head, text, command, width=92, height=28).grid(row=0, column=column, padx=(8, 0))

        self.log_box = ctk.CTkTextbox(card, wrap="word", font=self._font(12, family=MONO_FONT), state="disabled")
        self.log_box.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 16))
        for tag, color in LOG_COLORS.items():
            self.log_box.tag_config(tag, foreground=color)
        self.log_box.tag_config("ascii", wrap="none")

    # ===================================================================== #
    # Outils : file d'attente UI, tâches de fond, journal, état
    # ===================================================================== #
    def post(self, callback: Callable[[], None]) -> None:
        """Demande l'exécution de ``callback`` dans le thread de l'interface."""
        self._ui_queue.put(callback)

    def _pump_ui_queue(self) -> None:
        try:
            while not self._closing:
                try:
                    callback = self._ui_queue.get_nowait()
                except queue.Empty:
                    break
                try:
                    callback()
                except Exception:  # une erreur d'affichage ne doit pas tuer l'application
                    log.debug("Erreur dans l'interface", exc_info=True)
        finally:
            if not self._closing:
                self.after(50, self._pump_ui_queue)

    def run_background(self, func: Callable, *args, on_done: Callable | None = None,
                       on_error: Callable[[BaseException], None] | None = None, name: str = "tache") -> None:
        """Exécute ``func(*args)`` dans un thread ; les rappels s'exécutent dans le thread UI."""

        def worker() -> None:
            try:
                result = func(*args)
            except Exception as exc:  # transmise à l'interface
                log.debug("Échec de la tâche %s", name, exc_info=True)
                # exc est lié en argument par défaut : Python l'efface à la sortie du bloc except
                if on_error is not None:
                    self.post(lambda exc=exc: on_error(exc))
                else:
                    self.post(lambda exc=exc: self.log(f"Erreur inattendue ({name}) : {exc}", "error"))
            else:
                if on_done is not None:
                    self.post(lambda: on_done(result))

        threading.Thread(target=worker, name=f"vpnbook-{name}", daemon=True).start()

    def log(self, message: str, level: str = "info") -> None:
        """Ajoute une ligne au journal (appelable depuis n'importe quel thread)."""
        if threading.current_thread() is threading.main_thread():
            self._append_log(message, level)
        else:
            self.post(lambda: self._append_log(message, level))

    def _append_log(self, message: str, level: str = "info") -> None:
        if self._closing:
            return
        self.log_box.configure(state="normal")
        self.log_box.insert("end", f"[{datetime.now():%H:%M:%S}] ", "time")
        if level in LOG_COLORS:
            self.log_box.insert("end", message + "\n", level)
        else:
            self.log_box.insert("end", message + "\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _append_ascii(self, art: str) -> None:
        self.log_box.configure(state="normal")
        self.log_box.insert("end", art.rstrip("\n") + "\n\n", ("ascii",))
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _set_status(self, kind: str, text: str | None = None) -> None:
        color = {"connected": "green", "connecting": "orange", "disconnected": "red"}[kind]
        default = {"connected": "Connecté", "connecting": "Connexion…", "disconnected": "Déconnecté"}[kind]
        self.status_dot.configure(text_color=COLORS[color])
        self.status_label.configure(text=text or default)

    def _set_busy(self, busy: bool, cancellable: bool = False) -> None:
        self.busy = busy
        state = "disabled" if busy else "normal"
        for widget in (self.connect_button, self.best_button, self.protocol_button, self.server_menu,
                       self.transport_menu, self.split_checkbox, self.refresh_button):
            widget.configure(state=state)
        if busy and cancellable:
            self.disconnect_button.configure(text="Annuler", state="normal")
        else:
            self.disconnect_button.configure(text="Se déconnecter", state=state)
        if busy:
            self.progress.configure(mode="indeterminate", progress_color=COLORS["green"])
            self.progress.start()
        else:
            self.progress.stop()
            # au repos, la barre est invisible (sinon CustomTkinter dessine un point vert)
            self.progress.configure(mode="determinate", progress_color=self.progress.cget("fg_color"))
            self.progress.set(0)

    # ===================================================================== #
    # Démarrage
    # ===================================================================== #
    def _startup(self) -> None:
        self.log(f"{APP_NAME} {__version__} démarré.")
        if self.settings.cached_password:
            self._set_password(self.settings.cached_password)
            self.password_info.configure(text="Dernier mot de passe connu, vérification sur vpnbook.com…")
        self._refresh_servers()
        self._fetch_password(initial=True)
        self.run_background(self._detect_existing_connection, on_done=self._on_existing_connection,
                            name="detection")

    def _detect_existing_connection(self) -> tuple[str, str] | None:
        """Détecte une connexion déjà active (OpenVPN lancé par une session précédente, ou PPTP).

        Retourne (protocole, identifiant du serveur) ou None.
        """
        openvpn = self.backends.get(PROTO_OPENVPN)
        if isinstance(openvpn, OpenVPNBackend) and openvpn.reattach(self.log):
            return PROTO_OPENVPN, str(openvpn.session.get("server_id", ""))
        pptp = self.backends.get(PROTO_PPTP)
        if isinstance(pptp, PPTPBackend) and pptp.unavailable_reason() is None and pptp.is_connected():
            hostname = pptp.configured_server() or ""
            return PROTO_PPTP, hostname.split(".")[0]
        return None

    def _on_existing_connection(self, found: tuple[str, str] | None) -> None:
        if not found or self.busy:
            return
        protocol, server_id = found
        server = self.server_list.by_id(server_id) if server_id else None
        if server_id and server is None:
            self._pending_active_id = server_id  # la liste des serveurs n'est pas encore chargée
        self.active = (protocol, server)
        name = server.id if server else (server_id or "serveur inconnu")
        self._set_status("connected", f"Connecté · {name} ({protocol})")
        self.log(f"Une connexion {protocol} déjà active a été détectée ({name}).", "success")
        self._schedule_monitor(500)

    # ===================================================================== #
    # Serveurs
    # ===================================================================== #
    def _refresh_servers(self) -> None:
        self.refresh_button.configure(state="disabled")
        self.server_info.configure(text="Récupération de la liste des serveurs…")
        self.run_background(fetch_servers, on_done=self._on_servers_loaded, on_error=self._on_servers_error,
                            name="serveurs")

    def _on_servers_error(self, exc: BaseException) -> None:
        if not self.busy:
            self.refresh_button.configure(state="normal")
        self.log(f"Impossible de charger la liste des serveurs : {exc}", "error")

    def _on_servers_loaded(self, server_list: ServerList) -> None:
        self.server_list = server_list
        level = "warning" if server_list.source == "secours" else "info"
        self.log(f"{len(server_list.servers)} serveurs chargés ({SOURCE_LABELS.get(server_list.source, '?')}).", level)
        if self._pending_active_id and self.active:
            self.active = (self.active[0], server_list.by_id(self._pending_active_id))
            self._pending_active_id = ""
        self._populate_server_menu()
        self._maybe_autoconnect()
        self.server_info.configure(text="Mesure des latences…")
        hosts = [(s.hostname, latency_ports(s)) for s in server_list.servers]
        self.run_background(latency.measure_many, hosts, on_done=self._on_latencies,
                            on_error=lambda exc: self._on_latencies({}), name="latences")

    def _on_latencies(self, results: dict[str, float | None]) -> None:
        self.latencies.update(results)
        if not self.busy:
            self.refresh_button.configure(state="normal")
        self._preselect_best_server()
        self._populate_server_menu()
        if results and all(value is None for value in results.values()):
            self.log("Aucune latence mesurable (réseau filtré ?) : le choix automatique se fera sur la charge.",
                     "warning")

    def _populate_server_menu(self) -> None:
        protocol = self.protocol_var.get()
        servers = self.server_list.for_protocol(protocol)
        self._label_to_server = {format_server_label(s, self.latencies.get(s.hostname)): s for s in servers}
        labels = list(self._label_to_server)
        if not labels:
            self.server_menu.configure(values=[NO_SERVER])
            self.server_var.set(NO_SERVER)
        else:
            self.server_menu.configure(values=labels)
            label = next((lbl for lbl, s in self._label_to_server.items() if s.id == self._selected_server_id),
                         labels[0])
            self.server_var.set(label)
            self._selected_server_id = self._label_to_server[label].id
        self._update_server_info()

    def _update_server_info(self) -> None:
        protocol = self.protocol_var.get()
        count = len(self.server_list.for_protocol(protocol))
        if not self.server_list.source:
            return
        text = f"{count} serveur(s) {protocol} · liste : {SOURCE_LABELS.get(self.server_list.source, '?')}."
        reason = self.backends[protocol].unavailable_reason()
        if self.split_var.get():
            text += "\nSplit tunneling activé : votre navigation ne passe pas par le VPN."
        if reason:
            text += f"\n⚠ {reason}"
        elif protocol == PROTO_PPTP:
            text += "\nPPTP : aucun logiciel requis, mais chiffrement faible et facile à bloquer. Préférez OpenVPN."
        elif not system.is_admin():
            text += "\nOpenVPN demandera les droits administrateur au moment de la connexion."
        self.server_info.configure(text=text)

    def _preselect_best_server(self) -> None:
        if self._user_picked_server or self.busy:
            return
        best = pick_best_server(self.server_list.for_protocol(self.protocol_var.get()), self.latencies)
        if best is not None:
            self._selected_server_id = best.id

    def _selected_server(self) -> Server | None:
        return self._label_to_server.get(self.server_var.get())

    def _on_server_change(self, label: str) -> None:
        server = self._label_to_server.get(label)
        if server:
            self._selected_server_id = server.id
            self._user_picked_server = True
            self._save_settings()

    def _on_protocol_change(self, _value: str | None = None) -> None:
        self._update_protocol_widgets()
        self._preselect_best_server()
        self._populate_server_menu()
        self._save_settings()

    def _update_protocol_widgets(self) -> None:
        if self.protocol_var.get() == PROTO_OPENVPN:
            self.transport_label.grid()
            self.transport_menu.grid()
        else:
            self.transport_label.grid_remove()
            self.transport_menu.grid_remove()

    def _transport_id(self) -> str:
        label = self.transport_var.get()
        return next((key for key, value in OPENVPN_TRANSPORTS.items() if value == label), DEFAULT_OPENVPN_TRANSPORT)

    # ===================================================================== #
    # Mot de passe
    # ===================================================================== #
    def _set_password(self, password: str) -> None:
        self.password_entry.delete(0, "end")
        self.password_entry.insert(0, password)

    def _toggle_password(self) -> None:
        self._password_visible = not self._password_visible
        self.password_entry.configure(show="" if self._password_visible else "●")
        self.show_button.configure(text="Masquer" if self._password_visible else "Afficher")

    def _fetch_password(self, initial: bool = False) -> None:
        self.fetch_button.configure(state="disabled")
        if not initial:
            self.log("Récupération du mot de passe sur vpnbook.com…")
        self.run_background(fetch_credentials, on_done=self._apply_credentials, on_error=self._on_credentials_error,
                            name="mot-de-passe")

    def _apply_credentials(self, creds: Credentials) -> None:
        self.fetch_button.configure(state="normal")
        current = self.password_entry.get().strip()
        if current != creds.password:
            self._set_password(creds.password)
            if current:
                self.log("Le mot de passe VPNBook a changé : le nouveau a été récupéré.", "success")
            else:
                self.log("Mot de passe VPNBook récupéré.", "success")
        else:
            self.log("Mot de passe VPNBook à jour.")
        updated = f", modifié le {creds.updated}" if creds.updated else ""
        self.password_info.configure(text=f"Récupéré automatiquement sur vpnbook.com{updated}. "
                                          "VPNBook le change toutes les une à deux semaines.")
        self.settings.cached_password = creds.password
        self.settings.cached_password_updated = creds.updated
        self._save_settings()
        self._credentials_checked = True
        self._maybe_autoconnect()

    def _on_credentials_error(self, exc: BaseException) -> None:
        self.fetch_button.configure(state="normal")
        self._credentials_checked = True
        self.after_idle(self._maybe_autoconnect)
        self.log(f"Impossible de récupérer le mot de passe : {exc}", "error")
        if self.password_entry.get().strip():
            self.password_info.configure(text="Site injoignable : dernier mot de passe connu utilisé "
                                              "(il a peut-être changé depuis).")
        else:
            self.password_info.configure(text=f"Site injoignable : recopiez le mot de passe affiché sur {FREEVPN_URL}")

    # ===================================================================== #
    # Connexion / déconnexion
    # ===================================================================== #
    def _maybe_autoconnect(self) -> None:
        """Connexion automatique demandée par --connect, une fois serveurs et mot de passe prêts."""
        if not self._autoconnect_id or not self.server_list.source or not self._credentials_checked:
            return
        server_id, self._autoconnect_id = self._autoconnect_id, ""
        if self.busy or self.active:
            return
        server = self.server_list.by_id(server_id)
        if server is None or not server.supports(PROTO_OPENVPN):
            self.log(f"Connexion automatique impossible : serveur OpenVPN « {server_id} » introuvable.", "warning")
            return
        self.protocol_var.set(PROTO_OPENVPN)
        self._update_protocol_widgets()
        self._selected_server_id = server.id
        self._user_picked_server = True
        self._populate_server_menu()
        self.log("Droits administrateur obtenus : connexion automatique…")
        self._on_connect_clicked(server)

    def _check_backend_ready(self, backend: VPNBackend, server: Server | None = None) -> bool:
        reason = backend.unavailable_reason()
        if reason:
            if backend.protocol == PROTO_OPENVPN:
                if messagebox.askyesno("OpenVPN introuvable",
                                       f"{reason}\n\nOuvrir la page de téléchargement d'OpenVPN ?", parent=self):
                    system.open_url(OPENVPN_DOWNLOAD_URL)
            else:
                messagebox.showerror("PPTP indisponible", reason, parent=self)
            return False
        if backend.requires_admin and not system.is_admin():
            if system.IS_WINDOWS:
                if messagebox.askyesno(
                    "Droits administrateur requis",
                    "OpenVPN a besoin des droits administrateur pour créer la carte réseau virtuelle et les routes."
                    "\n\nRelancer l'application en tant qu'administrateur ?", parent=self,
                ):
                    self._save_settings()
                    if system.relaunch_as_admin(["--connect", server.id] if server else None):
                        self._quit_without_prompt()
                    else:
                        messagebox.showerror("Élévation impossible",
                                             "Windows n'a pas pu relancer l'application en administrateur.",
                                             parent=self)
            else:
                messagebox.showerror("Droits administrateur requis",
                                     "OpenVPN doit être lancé avec les droits root : relancez l'application "
                                     "avec « sudo ».", parent=self)
            return False
        return True

    def _on_connect_clicked(self, server: Server | None = None) -> None:
        if self.busy:
            return
        protocol = self.protocol_var.get()
        server = server or self._selected_server()
        if server is None:
            messagebox.showwarning("Serveur", "Aucun serveur sélectionné (la liste est peut-être encore en "
                                              "cours de chargement).", parent=self)
            return
        backend = self.backends[protocol]
        if not self._check_backend_ready(backend, server):
            return
        password = self.password_entry.get().strip()
        if not password:
            messagebox.showwarning("Mot de passe", "Le mot de passe est vide : cliquez sur « Récupérer » ou "
                                                   f"recopiez-le depuis {FREEVPN_URL}.", parent=self)
            return
        credentials = Credentials(DEFAULT_USERNAME, password)
        split = bool(self.split_var.get())
        transport = self._transport_id()
        self._save_settings()

        self._cancel_requested = False
        self._set_busy(True, cancellable=True)
        self._set_status("connecting", f"Connexion à {server.id}…")
        port = f", port {OPENVPN_TRANSPORTS[transport].split(' (')[0]}" if protocol == PROTO_OPENVPN else ""
        self.log(f"Connexion {protocol} à {server.hostname} ({server.country_fr}{port})…")
        if split:
            self.log("Split tunneling activé : seul le trafic du réseau VPN passera par le tunnel.")
        self.run_background(
            self._connect_worker, protocol, server, credentials, split, transport,
            on_done=lambda used: self._on_connected(protocol, server, used),
            on_error=lambda exc: self._on_connect_failed(exc),
            name="connexion",
        )

    def _connect_worker(self, protocol: str, server: Server, credentials: Credentials, split: bool,
                        transport: str) -> Credentials:
        """Thread de connexion (n'accède jamais aux widgets)."""
        for other, other_backend in self.backends.items():
            if other != protocol and other_backend.unavailable_reason() is None and other_backend.is_active():
                self.log(f"Déconnexion de la connexion {other} active…")
                other_backend.disconnect(self.log)
        backend = self.backends[protocol]
        try:
            backend.connect(server, credentials, split_tunneling=split, log=self.log, transport=transport)
            return credentials
        except VPNError as exc:
            if not exc.auth_failed or self._cancel_requested:
                raise
            # VPNBook a peut-être changé le mot de passe depuis le dernier chargement
            self.log("Mot de passe refusé : recherche d'un nouveau mot de passe sur vpnbook.com…", "warning")
            try:
                fresh = fetch_credentials()
            except VPNBookError:
                raise exc from None
            if fresh.password == credentials.password:
                raise
            self.post(lambda: self._apply_credentials(fresh))
            self.log("Nouveau mot de passe trouvé, nouvelle tentative…")
            backend.connect(server, fresh, split_tunneling=split, log=self.log, transport=transport)
            return fresh

    def _on_connected(self, protocol: str, server: Server, credentials: Credentials) -> None:
        self._set_busy(False)
        if self._cancel_requested:  # annulé pendant le téléchargement du profil
            self.log("Connexion annulée.")
            self._start_disconnect()
            return
        self.active = (protocol, server)
        self._set_status("connected", f"Connecté · {server.id} ({protocol})")
        self.log(f"Connecté à {server.hostname} ({server.country_fr}) en {protocol}.", "success")
        art = ASCII_LOGOS.get(server.country_code.upper())
        if art:
            self._append_ascii(art)
        self.settings.cached_password = credentials.password
        self._save_settings()
        self._schedule_monitor(1000)

    def _on_connect_failed(self, exc: BaseException) -> None:
        self._set_busy(False)
        self.active = None
        self._set_status("disconnected")
        if self._cancel_requested:
            self.log("Connexion annulée.")
            return
        if isinstance(exc, VPNError):
            self.log(str(exc), "error")
            if exc.details:
                self.log(f"Détails : {exc.details}", "muted")
            details = exc.details if len(exc.details) < 700 else exc.details[-700:]
            message = str(exc) + (f"\n\nDétails :\n{details}" if details else "")
        else:
            log.exception("Erreur inattendue pendant la connexion", exc_info=exc)
            self.log(f"Erreur inattendue : {exc}", "error")
            message = f"Erreur inattendue : {exc}"
        messagebox.showerror("Échec de la connexion", message, parent=self)

    def _on_best_clicked(self) -> None:
        if self.busy:
            return
        protocol = self.protocol_var.get()
        servers = self.server_list.for_protocol(protocol)
        if not servers:
            messagebox.showwarning("Serveur", f"Aucun serveur {protocol} disponible.", parent=self)
            return
        self.log("Recherche du meilleur serveur (latence et charge)…")
        self._set_busy(True)
        hosts = [(s.hostname, latency_ports(s)) for s in servers]
        self.run_background(latency.measure_many, hosts,
                            on_done=lambda results: self._on_best_measured(servers, results),
                            on_error=lambda exc: self._on_best_measured(servers, {}), name="meilleur-serveur")

    def _on_best_measured(self, servers: list[Server], results: dict[str, float | None]) -> None:
        self._set_busy(False)
        self.latencies.update(results)
        best = pick_best_server(servers, self.latencies)
        if best is None:
            self.log("Aucun serveur joignable.", "error")
            return
        self._selected_server_id = best.id
        self._populate_server_menu()
        latency_ms = self.latencies.get(best.hostname)
        details = [f"{latency_ms:.0f} ms" if latency_ms is not None else "latence inconnue"]
        if best.load_label:
            details.append(best.load_label)
        self.log(f"Meilleur serveur : {best.hostname} ({best.country_fr}, {', '.join(details)}).")
        self._on_connect_clicked(best)

    def _on_disconnect_clicked(self) -> None:
        if self.busy:
            if not self._cancel_requested and self.disconnect_button.cget("text") == "Annuler":
                self._cancel_requested = True
                self.log("Annulation de la connexion en cours…")
                backend = self.backends[self.protocol_var.get()]
                threading.Thread(target=backend.disconnect, args=(self.log,), daemon=True).start()
            return
        self._start_disconnect()

    def _start_disconnect(self, then: Callable[[], None] | None = None) -> None:
        self._set_busy(True)
        self.log("Déconnexion…")

        def finished(result: bool | BaseException) -> None:
            self._on_disconnected(result if isinstance(result, bool) else False)
            if then is not None:
                then()

        self.run_background(self._disconnect_worker, on_done=finished, on_error=finished, name="deconnexion")

    def _disconnect_worker(self) -> bool:
        done = False
        for protocol, backend in self.backends.items():
            if backend.unavailable_reason() is not None:
                continue
            if backend.is_active() or (self.active and self.active[0] == protocol):
                done = backend.disconnect(self.log) or done
        return done

    def _on_disconnected(self, done: bool) -> None:
        self._set_busy(False)
        self.active = None
        self._set_status("disconnected")
        self.latency_label.configure(text="Latence : —")
        if done:
            self.log("Déconnecté.", "success")
        else:
            self.log("Aucune connexion VPN active.")

    def _on_backend_state(self, protocol: str, state: str, detail: str) -> None:
        """Changement d'état signalé par un moteur (reconnexion, perte de connexion…)."""
        if self.busy or not self.active or self.active[0] != protocol:
            return
        server = self.active[1]
        name = server.id if server else protocol
        if state == "RECONNECTING":
            self._set_status("connecting", f"Reconnexion à {name}…")
        elif state == "CONNECTED":
            self._set_status("connected", f"Connecté · {name} ({protocol})")
        elif state == "DISCONNECTED":
            self.active = None
            self._set_status("disconnected")
            self.latency_label.configure(text="Latence : —")
            if detail:
                self.log(f"Connexion {protocol} perdue ({detail}).", "error")

    # ===================================================================== #
    # Surveillance de la connexion (latence, coupure)
    # ===================================================================== #
    def _schedule_monitor(self, delay_ms: int = MONITOR_INTERVAL_MS) -> None:
        if not self._monitor_scheduled and not self._closing:
            self._monitor_scheduled = True
            self.after(delay_ms, self._monitor_tick)

    def _monitor_tick(self) -> None:
        self._monitor_scheduled = False
        if self._closing or self.active is None:
            return
        if self._monitor_running or self.busy:
            self._schedule_monitor()
            return
        protocol, server = self.active
        backend = self.backends[protocol]
        self._monitor_running = True

        def check() -> tuple[bool, float | None]:
            active = backend.is_active()
            if not active or server is None:
                return active, None
            return active, latency.measure_latency(server.hostname, latency_ports(server))

        self.run_background(check, on_done=lambda result: self._on_monitor(protocol, result),
                            on_error=lambda exc: self._on_monitor(protocol, (True, None)), name="surveillance")

    def _on_monitor(self, protocol: str, result: tuple[bool, float | None]) -> None:
        self._monitor_running = False
        if self.active is None or self.active[0] != protocol or self.busy:
            self._schedule_monitor()
            return
        active, latency_ms = result
        if not active:
            self.active = None
            self._set_status("disconnected")
            self.latency_label.configure(text="Latence : —")
            self.log(f"La connexion {protocol} n'est plus active.", "error")
            return
        self.latency_label.configure(
            text=f"Latence : {latency_ms:.0f} ms" if latency_ms is not None else "Latence : non mesurable")
        self._schedule_monitor()

    # ===================================================================== #
    # Journal, apparence, réglages, fermeture
    # ===================================================================== #
    def _copy_log(self) -> None:
        self.clipboard_clear()
        self.clipboard_append(self.log_box.get("1.0", "end-1c"))
        self.log("Journal copié dans le presse-papiers.")

    def _save_log(self) -> None:
        path = filedialog.asksaveasfilename(
            parent=self, title="Enregistrer le journal", defaultextension=".txt",
            initialfile=f"vpnbook-journal-{datetime.now():%Y%m%d-%H%M%S}.txt",
            filetypes=[("Fichier texte", "*.txt"), ("Tous les fichiers", "*.*")],
        )
        if not path:
            return
        try:
            Path(path).write_text(self.log_box.get("1.0", "end-1c") + "\n", encoding="utf-8")
        except OSError as exc:
            messagebox.showerror("Erreur", f"Impossible d'enregistrer le journal :\n{exc}", parent=self)
            return
        self.log(f"Journal enregistré : {path}", "success")

    def _clear_log(self) -> None:
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")

    def _on_appearance_change(self, label: str) -> None:
        self.settings.appearance = APPEARANCES.get(label, "dark")
        ctk.set_appearance_mode(self.settings.appearance)
        self._save_settings()

    def _save_settings(self, *_args) -> None:
        self._update_server_info()
        self.settings.protocol = self.protocol_var.get()
        if self._selected_server_id and self._user_picked_server:
            self.settings.server_id = self._selected_server_id
        self.settings.openvpn_transport = self._transport_id()
        self.settings.split_tunneling = bool(self.split_var.get())
        self.settings.save()

    def _on_close(self) -> None:
        if self._closing:
            return
        if self.busy and not messagebox.askyesno("Opération en cours", "Une opération est en cours. "
                                                                         "Quitter quand même ?", parent=self):
            return
        openvpn = self.backends.get(PROTO_OPENVPN)
        if isinstance(openvpn, OpenVPNBackend) and openvpn.is_active():
            answer = messagebox.askyesnocancel(
                "Connexion OpenVPN active",
                "La connexion OpenVPN est active.\n\n"
                "Oui : se déconnecter puis quitter.\n"
                "Non : quitter en laissant la connexion active (l'application s'y rattachera au prochain "
                "lancement).\n"
                "Annuler : revenir à l'application.", parent=self)
            if answer is None:
                return
            if answer:
                self._start_disconnect(then=self._quit_without_prompt)
                return
            openvpn.detach()
        elif self.active and self.active[0] == PROTO_PPTP:
            answer = messagebox.askyesnocancel(
                "Connexion PPTP active",
                "La connexion PPTP est active.\n\n"
                "Oui : se déconnecter puis quitter.\n"
                "Non : quitter en laissant la connexion active.\n"
                "Annuler : revenir à l'application.", parent=self)
            if answer is None:
                return
            if answer:
                self._start_disconnect(then=self._quit_without_prompt)
                return
        self._quit_without_prompt()

    def _quit_without_prompt(self) -> None:
        if self._closing:
            return
        self._save_settings()
        self.destroy()

    def destroy(self) -> None:
        self._closing = True
        logging.getLogger("vpnbook_gui").removeHandler(self._gui_log_handler)
        super().destroy()


def _set_windows_app_id() -> None:
    """Icône distincte dans la barre des tâches (sinon regroupée avec Python)."""
    if system.IS_WINDOWS:
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("VPNBookGUI.App")
        except (AttributeError, OSError):
            pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="vpnbook-gui",
                                     description=f"{APP_NAME} : client pour les VPN gratuits VPNBook")
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    parser.add_argument("--debug", action="store_true", help="journalisation détaillée dans la console")
    parser.add_argument("--connect", metavar="SERVEUR", default="",
                        help="se connecter en OpenVPN à ce serveur (ex. fr200) dès le démarrage")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s : %(message)s")
    _set_windows_app_id()
    try:
        app = App(autoconnect=args.connect)
    except tk.TclError as exc:
        print(f"Impossible d'ouvrir l'interface graphique : {exc}", file=sys.stderr)
        return 1
    app.mainloop()
    return 0
