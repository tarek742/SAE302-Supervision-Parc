"""Serveur TCP de supervision (SAÉ 3.02).

Les agents se connectent, s'authentifient avec leur nom et leur secret,
puis envoient leurs métriques qui sont stockées dans PostgreSQL.
Un thread à part signale les agents qui ne donnent plus de nouvelles.
"""

import json
import os
import socket
import sys
import time
from threading import Thread

import psycopg
from dotenv import load_dotenv

# On ajoute la racine du projet au path pour importer db/security.py et lire le .env
RACINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RACINE)
from db.security import verify_secret

load_dotenv(os.path.join(RACINE, ".env"))

HOST = "0.0.0.0"
PORT = 8080
INTERVALLE_SURVEILLANCE_S = 10


def connecter_bdd():
    """Ouvre une connexion PostgreSQL avec les infos du .env."""
    return psycopg.connect(
        host=os.getenv("DB_HOST", "127.0.0.1"),
        port=int(os.getenv("DB_PORT", "5432")),
        dbname=os.getenv("DB_NAME", "sae_supervision"),
        user=os.getenv("DB_USER", "sae_app"),
        password=os.getenv("DB_PASSWORD", ""),
        connect_timeout=5,
    )


class SurveillantAgents(Thread):
    """Vérifie régulièrement quels agents sont en ligne ou hors ligne."""

    def __init__(self, intervalle=INTERVALLE_SURVEILLANCE_S):
        Thread.__init__(self, daemon=True)
        self.intervalle = intervalle
        # Dernier état connu de chaque agent (True = en ligne, False = hors ligne)
        self.etats_agents = {}

    def verifier_agents(self):
        """Compare l'état actuel de chaque agent avec le précédent et affiche les changements."""
        try:
            with connecter_bdd() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT
                            a.id,
                            a.agent_name,
                            COALESCE(t.offline_after_s, 60) AS delai_max,
                            (
                                a.last_seen IS NULL
                                OR a.last_seen < NOW() - make_interval(secs => COALESCE(t.offline_after_s, 60))
                            ) AS est_hors_ligne
                        FROM agents a
                        LEFT JOIN thresholds t ON t.agent_id = a.id
                        ORDER BY a.id
                        """
                    )
                    lignes = cur.fetchall()
        except psycopg.Error as e:
            print(f"[SURVEILLANCE][BDD] Erreur lors de la vérification : {e}")
            return

        for agent_id, agent_name, delai_max, est_hors_ligne in lignes:
            en_ligne = not est_hors_ligne
            ancien_etat = self.etats_agents.get(agent_id)

            if ancien_etat is None:
                # Première vérification : on ne signale que les agents déjà hors ligne
                if not en_ligne:
                    print(f"[SURVEILLANCE] {agent_name} est HORS LIGNE")
            elif ancien_etat and not en_ligne:
                print(f"[ALERTE HORS LIGNE] {agent_name} ne répond plus depuis plus de {delai_max}s !")
            elif not ancien_etat and en_ligne:
                print(f"[RETOUR EN LIGNE] {agent_name} est de nouveau actif.")

            self.etats_agents[agent_id] = en_ligne

    def run(self):
        """Boucle principale de surveillance exécutée en arrière-plan."""
        print("Surveillance des agents active...")
        while True:
            self.verifier_agents()
            time.sleep(self.intervalle)


class Handler(Thread):
    """Gère un agent connecté (un thread par connexion)."""

    def __init__(self, sock, client):
        Thread.__init__(self)
        self.sock = sock
        self.client = client
        self.authentifie = False
        self.agent_id = None
        self.agent_name = None

    def envoyer_json(self, reponse):
        """Envoie un dictionnaire en JSON suivi d'un retour à la ligne."""
        message = json.dumps(reponse) + "\n"
        self.sock.sendall(message.encode("utf-8"))

    def erreur(self, code, msg):
        """Raccourci pour envoyer une réponse d'erreur."""
        self.envoyer_json({"status": "error", "code": code, "msg": msg})

    def authentifier(self, data):
        """Vérifie le nom et le secret de l'agent, puis met à jour last_seen."""
        agent_name = data.get("agent_name")
        secret = data.get("secret")
        if not agent_name or not secret:
            self.erreur(400, "Identifiants manquants")
            return

        try:
            with connecter_bdd() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT id, secret_hash FROM agents WHERE agent_name = %s",
                        (agent_name,),
                    )
                    resultat = cur.fetchone()

                    if not resultat or not verify_secret(resultat[1], secret):
                        self.erreur(401, "Identifiants invalides")
                        return

                    self.agent_id = resultat[0]
                    self.agent_name = agent_name
                    self.authentifie = True

                    hostname = data.get("hostname")
                    if hostname:
                        cur.execute(
                            "UPDATE agents SET last_seen = NOW(), hostname = %s WHERE id = %s",
                            (str(hostname)[:128], self.agent_id),
                        )
                    else:
                        cur.execute(
                            "UPDATE agents SET last_seen = NOW() WHERE id = %s",
                            (self.agent_id,),
                        )
        except psycopg.Error as e:
            print(f"[BDD] Erreur lors de l'authentification : {e}")
            self.erreur(500, "Erreur base de donnees")
            return

        print(f"[{self.agent_name}] Authentifié depuis {self.client}")
        self.envoyer_json({"status": "ok", "code": 200, "msg": "Authentifie"})

    def enregistrer_metriques(self, data):
        """Contrôle les métriques reçues puis les insère en base."""
        cles = ("cpu", "ram", "disque", "octets_envoyes", "octets_recus")
        if not all(cle in data for cle in cles):
            self.erreur(400, "Champs de metriques manquants")
            return

        try:
            cpu = float(data["cpu"])
            ram = float(data["ram"])
            disque = float(data["disque"])
            # int() car la colonne est de type BIGINT
            octets_envoyes = int(data["octets_envoyes"])
            octets_recus = int(data["octets_recus"])
        except (TypeError, ValueError):
            self.erreur(400, "Valeurs de metriques invalides")
            return

        try:
            with connecter_bdd() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO measures (agent_id, cpu_pct, ram_pct, disk_pct, net_sent_bytes, net_recv_bytes)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        """,
                        (self.agent_id, cpu, ram, disque, octets_envoyes, octets_recus),
                    )
                    cur.execute(
                        "UPDATE agents SET last_seen = NOW() WHERE id = %s",
                        (self.agent_id,),
                    )
        except psycopg.Error as e:
            print(f"[BDD] Erreur lors de l'insertion : {e}")
            self.erreur(500, "Erreur base de donnees")
            return

        print(
            f"[{self.agent_name}] CPU={cpu}% | RAM={ram}% | Disque={disque}% | "
            f"Envoi={octets_envoyes}o | Recu={octets_recus}o"
        )
        self.envoyer_json({"status": "ok", "code": 201, "msg": "Metriques enregistrees"})

    def traiter_message(self, ligne):
        """Décode un message JSON et appelle la bonne fonction selon son type."""
        try:
            data = json.loads(ligne)
        except json.JSONDecodeError:
            self.erreur(400, "JSON invalide")
            return

        if not isinstance(data, dict):
            self.erreur(400, "Objet JSON attendu")
            return

        type_msg = data.get("type")

        if type_msg == "auth":
            self.authentifier(data)
        elif not self.authentifie:
            self.erreur(401, "Authentification requise")
        elif type_msg == "metrics":
            self.enregistrer_metriques(data)
        else:
            self.erreur(400, "Type de message inconnu")

    def run(self):
        """Lit le flux TCP et découpe chaque message complet terminé par '\\n'."""
        print(f"Nouvelle connexion de {self.client}")
        # Un message peut arriver en plusieurs morceaux, on les recolle dans le tampon
        tampon = ""
        try:
            while True:
                data = self.sock.recv(1024)
                if not data:
                    break

                tampon += data.decode("utf-8", errors="replace")

                # Chaque message se termine par un retour à la ligne
                while "\n" in tampon:
                    ligne, tampon = tampon.split("\n", 1)
                    ligne = ligne.strip()
                    if ligne:
                        self.traiter_message(ligne)

        except ConnectionResetError:
            print(f"Connexion coupée brutalement par {self.client}")
        finally:
            self.sock.close()
            nom = self.agent_name if self.agent_name else self.client
            print(f"Déconnexion de {nom}")


if __name__ == "__main__":
    SurveillantAgents().start()

    serveur = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    # Permet de relancer le serveur tout de suite sans attendre la libération du port
    serveur.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    serveur.bind((HOST, PORT))
    serveur.listen(5)
    print(f"Serveur TCP en écoute sur le port {PORT}...")

    try:
        while True:
            client_sock, client_addr = serveur.accept()
            Handler(client_sock, client_addr).start()
    except KeyboardInterrupt:
        print("\nArrêt du serveur.")
    finally:
        serveur.close()
