"""Moteurs de connexion VPN (OpenVPN et PPTP)."""

from vpnbook_gui.backends.base import VPNBackend, VPNError
from vpnbook_gui.backends.openvpn import OpenVPNBackend
from vpnbook_gui.backends.pptp import PPTPBackend

__all__ = ["OpenVPNBackend", "PPTPBackend", "VPNBackend", "VPNError"]
