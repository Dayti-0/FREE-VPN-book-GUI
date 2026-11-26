# Journal des modifications

## 2.0.0 (novembre 2026)

Réécriture complète après un audit : plus rien ne fonctionnait depuis la refonte du site de VPNBook.

### Corrigé

- **Mot de passe** : l'image `password.php` n'existe plus ; le mot de passe est lu en texte (carte
  « VPN Credentials », FAQ JSON-LD, texte de la page), quelle que soit la langue du site. S'il est
  refusé à la connexion, l'application relit le site et réessaie avec le nouveau mot de passe.
- **Serveurs** : la liste figée contenait 5 serveurs disparus (`UK175`, `DE21`, `PL155`, `CA198`,
  `US21`). Elle est maintenant lue sur l'API `/api/status` du site (protocoles, état, charge), puis
  sur la page `/freevpn`, puis dans une liste intégrée en dernier recours.
- **PPTP** : seuls `pl134`, `pl140` et `ca225` acceptent encore le PPTP ; les autres serveurs ne sont
  plus proposés dans ce mode.
- **Plantages** : la v1 modifiait l'interface, créait des images et ouvrait des boîtes de dialogue
  depuis des threads secondaires (Tkinter n'est pas thread-safe). Tout passe désormais par une file
  traitée dans le thread principal.
- **Injection de commandes** : `shell=True` avec le mot de passe et le serveur insérés dans la ligne de
  commande. Les commandes sont maintenant lancées sans shell, le script PowerShell est encodé
  (`-EncodedCommand`) et les noms de serveurs reçus du site sont validés.
- **Latence** : l'analyse de `ping` ne reconnaissait pas `temps<1ms` et dépendait de la langue de
  Windows ; la mesure se fait en TCP sur le port du VPN (443 ou 1723), `ping` en dernier recours, et
  en parallèle pour tous les serveurs.
- **Accents illisibles** dans les messages de `rasdial` (sortie OEM décodée en cp1252).
- **Fenêtres de console** qui clignotaient à chaque commande (`CREATE_NO_WINDOW`).
- `mdp.json` était écrit dans le dossier courant et versionné dans le dépôt (le `.gitignore` visait un
  autre nom de fichier).
- Le bouton « Rafraîchir image » et l'image du mot de passe, devenus inutiles, sont retirés.

### Ajouté

- **OpenVPN** : profils téléchargés depuis l'API du site pour 4 ports, vérifiés (les directives
  pouvant exécuter des commandes sont retirées), connexion pilotée par l'interface de gestion
  d'OpenVPN (identifiants jamais écrits sur le disque, suivi d'état en temps réel, reconnexion
  automatique, arrêt propre qui restaure les routes), demande d'élévation UAC si nécessaire.
- Compatible OpenVPN 2.6 et 2.7 : les commandes de gestion partent une par une, car OpenVPN 2.7
  sous Windows perd les commandes reçues d'un coup (problème trouvé par le test de connexion réelle
  sous Windows de la CI).
- Après la fenêtre UAC, l'instance relancée en administrateur se connecte d'elle-même au serveur choisi.
- Rattachement à une connexion OpenVPN restée active après la fermeture de l'application.
- Détection d'une connexion PPTP déjà active au démarrage.
- Choix du meilleur serveur selon la latence **et** la charge publiée par VPNBook. Les serveurs
  « sans rapport récent » sur le site (constatés hors service : ils refusaient les connexions)
  sont signalés dans la liste et passent en dernier ; une connexion refusée n'est plus masquée
  par le repli sur `ping`.
- Annulation d'une connexion en cours, déconnexion propre avant de quitter.
- Messages d'erreur RAS (691, 619, 800, 807, 868…) et OpenVPN expliqués en français.
- Journal horodaté et coloré : copier, enregistrer sous…, effacer.
- Thème sombre / clair / système ; réglages mémorisés dans `%APPDATA%\VPNBookGUI`.
- Mise en page sur deux colonnes, adaptée aux écrans de portable.
- Paquet Python `vpnbook_gui`, `pyproject.toml`, lanceur sans console `VPNBookGUI.pyw`.
- Tests automatisés (site, latence, PPTP simulé, OpenVPN avec un faux binaire et avec le vrai),
  analyse `ruff`, intégration continue Linux et Windows, exécutable Windows construit par la CI.

### Supprimé

- Dépendances `Pillow` et `cloudscraper` (plus nécessaires : le site répond sans protection
  Cloudflare bloquante et il n'y a plus d'image à afficher).
