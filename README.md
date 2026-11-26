# VPNBook GUI : interface graphique pour le VPN gratuit VPNBook

![Python](https://img.shields.io/badge/Python-3.10%2B-blue)
![GUI](https://img.shields.io/badge/GUI-CustomTkinter-green)
![CI](https://github.com/Dayti-0/FREE-VPN-book-GUI/actions/workflows/ci.yml/badge.svg)
![License](https://img.shields.io/badge/License-MIT-yellow)

Application Windows en Python qui se connecte en un clic aux serveurs gratuits de
[VPNBook](https://www.vpnbook.com/freevpn), en **OpenVPN** (recommandé) ou en **PPTP**
(client VPN intégré à Windows, sans logiciel supplémentaire).

## Ce qui a changé dans la version 2

La version 1 ne fonctionnait plus du tout, parce que le site de VPNBook a été entièrement refait :

| Problème de la v1 | Correction dans la v2 |
|---|---|
| Le mot de passe était lu sur une image `password.php` qui n'existe plus (message d'erreur à chaque lancement) | Le mot de passe est lu en texte sur le site, avec plusieurs méthodes de secours, et rafraîchi automatiquement s'il est refusé |
| La liste des serveurs était figée dans le code : 5 serveurs sur 12 n'existent plus | La liste (protocoles, état, charge) est lue sur l'API de statut du site, avec une liste intégrée en secours |
| Le PPTP était proposé sur tous les serveurs, alors que seuls `pl134`, `pl140` et `ca225` l'acceptent encore | Chaque protocole ne propose que les serveurs qui le prennent en charge |
| Seul le PPTP (obsolète, souvent bloqué) était géré | Ajout d'OpenVPN, le protocole recommandé par VPNBook, sur les 10 autres serveurs |
| Plantages aléatoires : l'interface était modifiée depuis des threads | Toutes les mises à jour de l'interface passent par le thread principal |
| Commandes lancées avec `shell=True` : un mot de passe contenant `&` ou `"` cassait la connexion | Commandes lancées sans shell, script PowerShell encodé, noms de serveurs validés |
| Latence mesurée avec `ping` (dépend de la langue de Windows, ICMP souvent filtré, fenêtres de console) | Latence mesurée en TCP sur le port du VPN, `ping` en dernier recours |
| `mdp.json` écrit dans le dossier courant et versionné dans le dépôt | Réglages dans `%APPDATA%\VPNBookGUI\settings.json` |

Le détail complet est dans le [CHANGELOG](CHANGELOG.md).

## Fonctionnalités

- Connexion **OpenVPN** (ports TCP 443, TCP 80, UDP 53 ou UDP 25000) ou **PPTP**.
- Mot de passe VPNBook récupéré automatiquement (il change toutes les une à deux semaines).
- Liste des serveurs à jour avec leur latence et leur charge.
- Bouton **Meilleur serveur** : choisit le serveur selon la latence et la charge, puis s'y connecte.
- Suivi de la connexion : latence en direct, détection des coupures, reconnexion automatique d'OpenVPN.
- Option *split tunneling*.
- Journal d'activité horodaté (copier, enregistrer, effacer) et messages d'erreur expliqués en français.
- Thème sombre, clair ou celui du système ; les choix sont mémorisés.
- En quittant pendant une connexion OpenVPN, on peut la laisser active : l'application s'y rattache au
  lancement suivant.

## Installation

### Avec Python (Windows 10 ou 11)

1. Installez [Python 3.10 ou plus récent](https://www.python.org/downloads/) en cochant
   « Add python.exe to PATH » (l'option « tcl/tk and IDLE », cochée par défaut, est nécessaire).
2. Téléchargez ce dépôt, puis dans un terminal ouvert dans son dossier :

   ```bash
   pip install -r requirements.txt
   ```

3. Lancez l'application en double-cliquant sur **`VPNBookGUI.pyw`** (sans console), ou avec :

   ```bash
   python vpnbookgui.py
   ```

### Exécutable Windows (sans installer Python)

Chaque exécution de la CI produit `VPNBookGUI.exe` : onglet **Actions** du dépôt, dernière exécution
réussie, artefact **VPNBookGUI-windows**. L'exécutable n'est pas signé : Windows SmartScreen peut
demander une confirmation (« Informations complémentaires » puis « Exécuter quand même »).

### Pour utiliser OpenVPN

Installez **OpenVPN Community** (gratuit) depuis <https://openvpn.net/community-downloads/>.
OpenVPN doit créer une carte réseau virtuelle et des routes : l'application demande donc les droits
administrateur (fenêtre UAC) au moment de la première connexion OpenVPN. Le PPTP n'en a pas besoin.

## Utilisation

1. Choisissez le protocole : **OpenVPN** (recommandé) ou **PPTP**.
2. Choisissez un serveur (latence et charge sont affichées), ou cliquez sur **Meilleur serveur**.
3. En OpenVPN, gardez le port **TCP 443** sauf si votre réseau le bloque.
4. Cliquez sur **Se connecter**. Le mot de passe est déjà rempli ; **Récupérer** le relit sur le site.

| | OpenVPN | PPTP |
|---|---|---|
| Logiciel requis | OpenVPN Community | Aucun (intégré à Windows) |
| Sécurité | Excellente | Faible (chiffrement MS-CHAPv2 cassé) |
| Passe les pare-feu | Oui (TCP 443) | Souvent bloqué (protocole GRE) |
| Serveurs VPNBook | 10 (États-Unis, Canada, Royaume-Uni, Allemagne, France) | 3 (Pologne, Canada) |
| Droits administrateur | Oui | Non |

Le *split tunneling* ne fait passer par le VPN que le trafic destiné au réseau du VPN : votre navigation
n'est alors **pas** protégée. Laissez-le désactivé sauf besoin particulier.

## Dépannage

| Message | Que faire |
|---|---|
| Erreur 691 / « mot de passe refusé » | VPNBook a changé le mot de passe : l'application le relit et réessaie seule. Sinon, cliquez sur **Récupérer**. |
| Erreur 619, 800 ou 807 (PPTP) | Le PPTP est bloqué par la box, le pare-feu ou le réseau, ou le serveur est saturé : essayez un autre serveur ou OpenVPN. |
| « Le serveur ne répond pas » (OpenVPN) | Essayez un autre port (TCP 443 puis TCP 80) ou un autre serveur. |
| « OpenVPN n'est pas installé » | Installez OpenVPN Community (lien ci-dessus) puis relancez l'application. |
| « Aucune carte réseau OpenVPN disponible » | Réinstallez OpenVPN en gardant les pilotes Wintun / DCO, ou fermez l'autre logiciel VPN qui les utilise. |

Le journal complet d'OpenVPN se trouve dans `%APPDATA%\VPNBookGUI\openvpn\openvpn.log`. Pour un journal
détaillé de l'application, lancez `python vpnbookgui.py --debug`.

## Données et confidentialité

- Réglages et dernier mot de passe connu : `%APPDATA%\VPNBookGUI\settings.json`.
- Le mot de passe VPNBook est transmis à OpenVPN par son interface de gestion locale (127.0.0.1,
  protégée par un mot de passe aléatoire) : il n'est jamais écrit dans un fichier de configuration ni
  dans le journal.
- Les profils OpenVPN téléchargés sont vérifiés : les directives capables d'exécuter des commandes
  (`up`, `script-security 2`, `plugin`…) sont retirées avant le lancement d'OpenVPN.
- L'application ne contacte que `www.vpnbook.com` (mot de passe, serveurs, profils) et les serveurs VPN.
- VPNBook est un service gratuit, partagé et financé par la publicité : n'en attendez pas la
  confidentialité ni les débits d'un VPN payant.

## Développement

```
vpnbook_gui/
├── app.py              Interface CustomTkinter (aucun appel Tk depuis les threads)
├── vpnbook_client.py   Lecture du site : mot de passe, serveurs, profils OpenVPN
├── backends/
│   ├── openvpn.py      Pilotage d'openvpn via son interface de gestion
│   └── pptp.py         PPTP via PowerShell (Add/Set-VpnConnection) et rasdial
├── latency.py          Mesure de latence (TCP puis ping)
├── selection.py        Choix du meilleur serveur
├── settings.py         Réglages persistants
└── system.py           Sous-processus, droits administrateur, dossiers
```

```bash
pip install -r requirements-dev.txt
python -m pytest            # tests unitaires (sous Linux : xvfb-run -a python -m pytest)
ruff check .                # analyse du code
```

- `sudo python -m pytest -m integration` lance un vrai `openvpn` contre un serveur OpenVPN local
  (Linux, `openvpn` et `openssl` installés).
- Sous Windows, `set VPNBOOK_WINDOWS_INTEGRATION=1` avant `pytest` crée puis supprime une vraie
  connexion VPN Windows de test.
- `python scripts/e2e_openvpn.py` établit une vraie connexion OpenVPN à VPNBook (en split tunneling),
  la vérifie puis la ferme. En CI, ce test tourne sous Windows avec le bouton **Run workflow** ou un
  commit dont le message contient `[e2e]`.
- Construire l'exécutable :
  `pyinstaller --onefile --windowed --name VPNBookGUI --collect-data customtkinter VPNBookGUI.pyw`
