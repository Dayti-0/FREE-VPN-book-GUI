"""Faux exécutable ``openvpn`` pour les tests : imite l'interface de gestion.

Le comportement est choisi par une ligne ``# fake-mode: <mode>`` dans le profil :
- ``ok`` (défaut) : connexion réussie si le mot de passe vaut ``bonmotdepasse`` ;
- ``crash`` : erreur d'options au démarrage ;
- ``drop`` : connexion établie puis perdue au bout d'une seconde ;
- ``unreachable`` : le serveur ne répond jamais (tentatives en échec).
"""

import select
import socket
import sys
import time

EXPECTED_PASSWORD = "bonmotdepasse"


def arg(name, count=1):
    index = sys.argv.index(name)
    values = sys.argv[index + 1:index + 1 + count]
    return values if count > 1 else values[0]


def main():
    config = open(arg("--config"), encoding="utf-8").read()
    mode = "ok"
    for line in config.splitlines():
        if line.startswith("# fake-mode:"):
            mode = line.split(":", 1)[1].strip()
    with open(arg("--log"), "w", encoding="utf-8") as log:
        log.write("OpenVPN 2.6.99 (faux)\n")
    if mode == "crash":
        sys.stderr.write("Options error: Unrecognized option or missing parameter(s) in vpnbook.ovpn:3\n")
        sys.exit(1)

    host, port, pwfile = arg("--management", 3)
    password = open(pwfile, encoding="utf-8").read().strip()
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind((host, int(port)))
    server.listen(1)

    while True:  # une connexion de l'interface de gestion à la fois (rattachement possible)
        client, _ = server.accept()
        if serve(client, password, mode):
            break
    server.close()


def serve(client, password, mode):
    """Retourne True quand le faux OpenVPN doit se terminer."""
    stream = client.makefile("rwb", buffering=0)

    def send(text):
        stream.write((text + "\r\n").encode())

    def state(name, detail="", ip=""):
        send(f">STATE:{int(time.time())},{name},{detail},{ip},1.2.3.4,443,,,")

    stream.write(b"ENTER PASSWORD:")
    if stream.readline().decode().strip() != password:
        send("ERROR: bad password")
        client.close()
        return False
    send("SUCCESS: password is correct")
    send(">INFO:OpenVPN Management Interface Version 5 -- type 'help' for more info")
    if not getattr(serve, "started", False):
        send(">HOLD:Waiting for hold release:0")
    ctx = {"current": getattr(serve, "current", "CONNECTING"), "username": None, "connected_at": None}

    def handle(command):
        """Traite une commande ; retourne True/False pour terminer la session, None sinon."""
        if command in ("state on", "log on", "hold off"):
            send(f"SUCCESS: {command}")
        elif command == "state":
            send(f"{int(time.time())},{ctx['current']},SUCCESS,10.8.0.2,1.2.3.4,443,,,")
            send("END")
        elif command == "hold release":
            send("SUCCESS: hold release succeeded")
            if getattr(serve, "started", False):
                return None  # comme le vrai OpenVPN : un second « hold release » ne relance rien
            serve.started = True
            if mode == "unreachable":
                for _ in range(3):
                    state("TCP_CONNECT")
                    send(f">LOG:{int(time.time())},N,TCP: connect to [AF_INET]1.2.3.4:443 failed: Connection timed out")
                    state("RECONNECTING", "connection-failed")
            else:
                state("TCP_CONNECT")
                send(">PASSWORD:Need 'Auth' username/password")
        elif command.startswith("username "):
            ctx["username"] = command.split(" ", 2)[2].strip('"')
            send("SUCCESS: 'Auth' username entered, but not yet verified")
        elif command.startswith("password "):
            secret = command.split(" ", 2)[2].strip('"')
            send("SUCCESS: 'Auth' password entered, but not yet verified")
            if ctx["username"] == "vpnbook" and secret == EXPECTED_PASSWORD:
                state("AUTH")
                state("GET_CONFIG")
                state("ASSIGN_IP", "", "10.8.0.2")
                send(f">LOG:{int(time.time())},I,Initialization Sequence Completed")
                state("CONNECTED", "SUCCESS", "10.8.0.2")
                serve.current = ctx["current"] = "CONNECTED"
                ctx["connected_at"] = time.time()
            else:
                send(f">LOG:{int(time.time())},I,AUTH: Received control message: AUTH_FAILED")
                send(">PASSWORD:Verification Failed: 'Auth'")
                state("EXITING", "auth-failure")
                return True
        elif command == "signal SIGTERM":
            send("SUCCESS: signal SIGTERM thrown")
            state("EXITING", "SIGTERM")
            return True
        else:
            send(f"ERROR: unknown command [{command}]")
        return None

    pending = b""
    while True:
        if mode == "drop" and ctx["connected_at"] and time.time() - ctx["connected_at"] > 1:
            state("EXITING", "connection-reset")
            return True
        ready, _, _ = select.select([client], [], [], 0.2)
        if not ready:
            continue
        chunk = client.recv(4096)
        if not chunk:
            return False  # client parti : on reste « connecté » en attendant un rattachement
        pending += chunk
        *lines, pending = pending.split(b"\n")
        commands = [line.decode().strip() for line in lines if line.strip()]
        if len(commands) > 1:
            # Comportement observé avec OpenVPN 2.7 sous Windows : plusieurs commandes
            # reçues d'un coup -> la première est exécutée deux fois, les autres perdues.
            commands = [commands[0], commands[0]]
        for command in commands:
            result = handle(command)
            if result is not None:
                return result


if __name__ == "__main__":
    main()
