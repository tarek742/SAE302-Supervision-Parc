"""Point d'entrée du serveur TCP de supervision (SAÉ 3.02, thème 2)"""

import json
import math
import os
import socket
import sys
import threading
from pathlib import Path

from dotenv import load_dotenv

RACINE = Path(__file__).resolve().parent.parent
SERVEUR_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(RACINE))
sys.path.insert(0, str(SERVEUR_DIR))

from db.security import verify_secret

load_dotenv(RACINE / ".env")

from alertes import SurveillantAgents, envoyer_webhook, verifier_seuils_agent
from bdd import assurer_connexion, fermer_connexion

HOST = os.getenv("SERVER_HOST", "0.0.0.0")
PORT = int(os.getenv("SERVER_PORT", "8080"))


class AuthRefusee(Exception):
    """Levée quand le nom ou le secret de l'agent est invalide."""


class ClientHandler(threading.Thread):
    """Un thread par agent connecté : reçoit le JSON ligne par ligne et le traite."""

    def __init__(self, sock, adresse):
        super().__init__(daemon=True)
        self.sock = sock
        self.adresse = adresse
        self.agent_id = None
        self.agent_name = None
        self.conn = None

    def repondre(self, code, msg):
        """Envoie une réponse JSON terminée par un saut de ligne."""
        trame = json.dumps({"code": code, "msg": msg}) + "\n"
        self.sock.sendall(trame.encode("utf-8"))

    def authentifier(self, message):
        """Vérifie l'agent dans PostgreSQL (Argon2) et met à jour last_seen / hostname."""
        nom = message.get("agent_name")
        secret = message.get("secret")
        hostname = message.get("hostname")

        if not isinstance(nom, str) or not isinstance(secret, str) or not nom or not secret:
            self.repondre(400, "agent_name et secret requis")
            return

        if not isinstance(hostname, str) or not hostname.strip():
            hostname = None

        try:
            self.conn = assurer_connexion(self.conn)
            with self.conn.transaction():
                with self.conn.cursor() as cur:
                    cur.execute(
                        "SELECT id, secret_hash FROM agents WHERE agent_name = %s",
                        (nom,),
                    )
                    res = cur.fetchone()

                    if not res or not verify_secret(res[1], secret):
                        raise AuthRefusee()

                    agent_id = res[0]
                    cur.execute(
                        "UPDATE agents SET last_seen = NOW(), hostname = COALESCE(%s, hostname) WHERE id = %s",
                        (hostname, agent_id),
                    )
        except AuthRefusee:
            fermer_connexion(self.conn)
            self.conn = None
            self.repondre(401, "Authentification refusée")
            raise
        except Exception as e:
            print(f"[BDD] Erreur auth : {e}")
            fermer_connexion(self.conn)
            self.conn = None
            self.repondre(500, "Erreur base de données")
            return

        self.agent_id = agent_id
        self.agent_name = nom
        print(f"[{nom}] Authentifié")
        self.repondre(200, "Authentifié")

    def enregistrer_mesures(self, message):
        """Valide les métriques reçues, les insère en base et envoie les alertes si besoin."""
        try:
            disk_raw = message["disk"] if "disk" in message else message["disque"]
            sent_raw = message["net_sent"] if "net_sent" in message else message["octets_envoyes"]
            recv_raw = message["net_recv"] if "net_recv" in message else message["octets_recus"]

            cpu = float(message["cpu"])
            ram = float(message["ram"])
            disk = float(disk_raw)
            net_sent = int(float(sent_raw))
            net_recv = int(float(recv_raw))

            if not all(math.isfinite(v) for v in (cpu, ram, disk)):
                raise ValueError("valeur non finie")
        except (KeyError, TypeError, ValueError):
            self.repondre(400, "Champs métriques manquants ou invalides")
            return

        try:
            self.conn = assurer_connexion(self.conn)
            with self.conn.transaction():
                with self.conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO measures (agent_id, cpu_pct, ram_pct, disk_pct, net_sent_bytes, net_recv_bytes)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        """,
                        (self.agent_id, cpu, ram, disk, net_sent, net_recv),
                    )
                    cur.execute(
                        "UPDATE agents SET last_seen = NOW() WHERE id = %s",
                        (self.agent_id,),
                    )
                    notifs = verifier_seuils_agent(
                        cur,
                        self.agent_id,
                        self.agent_name,
                        {"CPU": cpu, "RAM": ram, "Disque": disk},
                    )
        except Exception as e:
            print(f"[BDD] Erreur insertion ({self.agent_name}) : {e}")
            fermer_connexion(self.conn)
            self.conn = None
            self.repondre(500, "Erreur base de données")
            return

        # On répond à l'agent d'abord pour éviter qu'un webhook lent ne le fasse timeout
        try:
            self.repondre(200, "Mesures enregistrées")
        finally:
            for msg in notifs:
                envoyer_webhook(msg)

    def run(self):
        print(f"Connexion de {self.adresse}")
        tampon = ""

        try:
            while True:
                data = self.sock.recv(4096)
                if not data:
                    break

                tampon += data.decode("utf-8", errors="replace")

                while "\n" in tampon:
                    ligne, tampon = tampon.split("\n", 1)
                    ligne = ligne.strip()
                    if not ligne:
                        continue

                    try:
                        message = json.loads(ligne)
                    except json.JSONDecodeError:
                        self.repondre(400, "JSON invalide")
                        continue

                    if not isinstance(message, dict):
                        self.repondre(400, "Objet JSON attendu")
                        continue

                    type_msg = message.get("type")
                    if type_msg == "auth":
                        self.authentifier(message)
                    elif type_msg == "metrics":
                        if self.agent_id is None:
                            self.repondre(401, "Non authentifié")
                        else:
                            self.enregistrer_mesures(message)
                    else:
                        self.repondre(400, "Type de message inconnu")
        except (AuthRefusee, ConnectionResetError, BrokenPipeError, OSError):
            pass
        finally:
            fermer_connexion(self.conn)
            self.sock.close()
            print(f"Déconnexion de {self.adresse}")


def demarrer_serveur():
    """Lance le thread de surveillance puis écoute les connexions TCP."""
    SurveillantAgents(intervalle=10).start()
    print("Surveillance des agents active")

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as serveur:
        serveur.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        serveur.bind((HOST, PORT))
        serveur.listen()
        print(f"Serveur TCP en écoute sur {HOST}:{PORT}")

        while True:
            sock, adresse = serveur.accept()
            ClientHandler(sock, adresse).start()


if __name__ == "__main__":
    demarrer_serveur()
