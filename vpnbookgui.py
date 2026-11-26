"""Lanceur de VPNBook GUI (compatible avec l'ancienne commande ``python vpnbookgui.py``).

Sous Windows, un double-clic sur ``VPNBookGUI.pyw`` lance l'application sans console.
"""

import sys

from vpnbook_gui.app import main

if __name__ == "__main__":
    sys.exit(main())
