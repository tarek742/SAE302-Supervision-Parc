"""Serveur central de supervision (SAÉ 3.02, thème 2).

Reçoit en TCP les mesures des agents (JSON, un message par ligne), les stocke
dans PostgreSQL et envoie une alerte par webhook quand un seuil est dépassé
ou qu'un agent ne donne plus de nouvelles.
"""

import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from dotenv import load_dotenv
import psycopg

# On ajoute la racine du projet au path pour importer db/security.py
RACINE_PROJET = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE_PROJET))

from db.security import verify_secret

load_dotenv(RACINE_PROJET / ".env")

HOST = os.getenv("SERVER_HOST", "0.0.0.0")
PORT = int(os.getenv("SERVER_PORT", "8080"))
WEBHOOK_URL = os.getenv("WEBHOOK_URL", "").strip()

# Seuils utilisés quand l'agent n'a pas de ligne dans la table thresholds
SEUILS_PAR_DEFAUT = {"CPU": 90.0, "RAM": 95.0, "Disque": 95.0}

# État de chaque agent (hors ligne ou non, ressource en alerte ou non).
# Le surveillant et les threads clients y écrivent, d'où le verrou.
etats_alertes = {}
verrou_alertes = threading.Lock()


class AuthRefusee(Exception):
    """Nom ou secret de l'agent incorrect."""


def connecter_bdd():
    """Connexion à PostgreSQL (paramètres lus dans le .env)."""
    return psycopg.connect(
        host=os.getenv("DB_HOST", "127.0.0.1"),
        port=int(os.getenv("DB_PORT", "5432")),
        dbname=os.getenv("DB_NAME", "sae302"),
        user=os.getenv("DB_USER", "sae_app"),
        password=os.getenv("DB_PASSWORD", ""),
        connect_timeout=5,
    )


def etat_de(agent_name):
    """Retourne l'état d'alerte d'un agent. À appeler avec le verrou pris."""
    return etats_alertes.setdefault(
        agent_name,
        {"hors_ligne": False, "CPU": False, "RAM": False, "Disque": False},
    )


def envoyer_webhook(message):
    """Affiche l'alerte dans la console et l'envoie au webhook s'il y en a un."""
    print(f"[ALERTE] {message}")
    if not WEBHOOK_URL:
        return

    requete = urllib.request.Request(
        WEBHOOK_URL,
        data=json.dumps({"content": message}).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "User-Agent": "SAE302-Supervision/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(requete, timeout=5):
            pass
    except urllib.error.URLError as e:
        print(f"[WEBHOOK] Échec de l'envoi : {e}")


def verifier_seuils_agent(cur, agent_id, agent_name, valeurs):
    """Compare les mesures aux seuils et retourne les alertes à envoyer.

    valeurs est de la forme {"CPU": 42.0, "RAM": 60.5, "Disque": 71.0}.
    On ne prévient qu'au changement d'état, pas à chaque mesure.
    """
    cur.execute(
        "SELECT cpu_crit, ram_crit, disk_crit FROM thresholds WHERE agent_id = %s",
        (agent_id,),
    )
    ligne = cur.fetchone()
    if ligne:
        limites = dict(zip(("CPU", "RAM", "Disque"), map(float, ligne)))
    else:
        limites = SEUILS_PAR_DEFAUT

    notifications = []
    with verrou_alertes:
        etat = etat_de(agent_name)
        for ressource, valeur in valeurs.items():
            limite = limites[ressource]
            en_alerte = valeur > limite

            if en_alerte and not etat[ressource]:
                etat[ressource] = True
                notifications.append(
                    f"ALERTE SEUIL ({ressource}) : {agent_name} a atteint {valeur:.1f} % (seuil : {limite:.0f} %)."
                )
            elif not en_alerte and etat[ressource]:
                etat[ressource] = False
                notifications.append(
                    f"RETOUR À LA NORMALE ({ressource}) : {agent_name} est redescendu à {valeur:.1f} % (seuil : {limite:.0f} %)."
                )

    return notifications


class SurveillantAgents(threading.Thread):
    """Thread qui repère les agents devenus silencieux et ceux qui reviennent."""

    def __init__(self, intervalle=10):
        super().__init__(daemon=True)
        self.intervalle = intervalle

    def lire_silences(self):
        """Retourne (nom, délai max, secondes de silence) pour chaque agent déjà vu."""
        with connecter_bdd() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT a.agent_name,
                           COALESCE(t.offline_after_s, 60) AS delai_max,
                           EXTRACT(EPOCH FROM (NOW() - a.last_seen)) AS silence_s
                    FROM agents a
                    LEFT JOIN thresholds t ON t.agent_id = a.id
                    WHERE a.last_seen IS NOT NULL
                    """
                )
                return cur.fetchall()

    def run(self):
        """Vérifie les agents toutes les `intervalle` secondes."""
        while True:
            time.sleep(self.intervalle)
            try:
                agents = self.lire_silences()
            except Exception as e:
                print(f"[SURVEILLANCE][BDD] Erreur lors de la vérification : {e}")
                continue

            for agent_name, delai_max, silence_s in agents:
                est_hors_ligne = silence_s > delai_max
                notification = None

                with verrou_alertes:
                    etat = etat_de(agent_name)
                    if est_hors_ligne and not etat["hors_ligne"]:
                        etat["hors_ligne"] = True
                        notification = (
                            f"AGENT HORS LIGNE : {agent_name} ne répond plus depuis {int(silence_s)} s (limite : {delai_max} s)."
                        )
                    elif not est_hors_ligne and etat["hors_ligne"]:
                        etat["hors_ligne"] = False
                        notification = f"AGENT EN LIGNE : {agent_name} est de nouveau actif."

                # Hors du verrou, pour ne pas le bloquer pendant la requête HTTP
                if notification:
                    envoyer_webhook(notification)


def envoyer_json(sock, payload):
    """Envoie le dictionnaire en JSON, terminé par un retour à la ligne."""
    sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))


def authentifier(sock, message):
    """Vérifie le nom et le secret de l'agent.

    Retourne (agent_id, nom) si c'est bon, None si on a déjà répondu par une
    erreur, et lève AuthRefusee si les identifiants sont faux.
    """
    nom = message.get("agent_name")
    secret = message.get("secret")
    hostname = message.get("hostname")

    if not nom or not secret:
        envoyer_json(sock, {"code": 400, "msg": "agent_name et secret requis"})
        return None

    try:
        with connecter_bdd() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, secret_hash FROM agents WHERE agent_name = %s",
                    (nom,),
                )
                resultat = cur.fetchone()

                if not resultat or not verify_secret(resultat[1], secret):
                    envoyer_json(sock, {"code": 401, "msg": "Authentification refusée"})
                    raise AuthRefusee()

                agent_id = resultat[0]
                # COALESCE : on garde l'ancien hostname si l'agent n'en envoie pas
                cur.execute(
                    "UPDATE agents SET last_seen = NOW(), hostname = COALESCE(%s, hostname) WHERE id = %s",
                    (hostname, agent_id),
                )
    except AuthRefusee:
        raise
    except Exception as e:
        print(f"[BDD] Erreur lors de l'authentification : {e}")
        envoyer_json(sock, {"code": 500, "msg": "Erreur base de données"})
        return None

    print(f"[{nom}] Authentifié")
    envoyer_json(sock, {"code": 200, "msg": "Authentifié"})
    return agent_id, nom


def enregistrer_mesures(sock, agent_id, agent_name, message):
    """Contrôle les mesures reçues, les insère en base, puis envoie les alertes."""
    try:
        disk_raw = message["disk"] if "disk" in message else message["disque"]
        sent_raw = message["net_sent"] if "net_sent" in message else message["octets_envoyes"]
        recv_raw = message["net_recv"] if "net_recv" in message else message["octets_recus"]

        cpu = float(message["cpu"])
        ram = float(message["ram"])
        disk = float(disk_raw)
        net_sent = int(float(sent_raw))
        net_recv = int(float(recv_raw))
    except (KeyError, TypeError, ValueError):
        envoyer_json(sock, {"code": 400, "msg": "Champs métriques manquants ou invalides"})
        return

    try:
        with connecter_bdd() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO measures (agent_id, cpu_pct, ram_pct, disk_pct, net_sent_bytes, net_recv_bytes)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (agent_id, cpu, ram, disk, net_sent, net_recv),
                )
                cur.execute(
                    "UPDATE agents SET last_seen = NOW() WHERE id = %s",
                    (agent_id,),
                )
                notifications = verifier_seuils_agent(
                    cur, agent_id, agent_name, {"CPU": cpu, "RAM": ram, "Disque": disk}
                )
    except Exception as e:
        print(f"[BDD] Erreur insertion mesures ({agent_name}) : {e}")
        envoyer_json(sock, {"code": 500, "msg": "Erreur base de données"})
        return

    # On envoie les alertes une fois la connexion BDD fermée
    for msg in notifications:
        envoyer_webhook(msg)

    envoyer_json(sock, {"code": 200, "msg": "Mesures enregistrées"})


def gerer_client(sock, adresse):
    """Gère un agent connecté (un thread par agent).

    Lit le flux TCP, découpe les messages sur les retours à la ligne puis
    appelle la fonction qui correspond au type ("auth" ou "metrics").
    """
    print(f"Nouvelle connexion de {adresse}")
    agent_id = None
    agent_name = None
    # Un message peut arriver en plusieurs morceaux, on les recolle ici
    tampon = ""

    try:
        while True:
            morceau = sock.recv(4096)
            if not morceau:
                break

            tampon += morceau.decode("utf-8", errors="replace")

            # Chaque message se termine par un retour à la ligne
            while "\n" in tampon:
                ligne, tampon = tampon.split("\n", 1)
                ligne = ligne.strip()
                if not ligne:
                    continue

                try:
                    message = json.loads(ligne)
                except json.JSONDecodeError:
                    envoyer_json(sock, {"code": 400, "msg": "JSON invalide"})
                    continue

                if not isinstance(message, dict):
                    envoyer_json(sock, {"code": 400, "msg": "Objet JSON attendu"})
                    continue

                type_msg = message.get("type")

                if type_msg == "auth":
                    identite = authentifier(sock, message)
                    if identite:
                        agent_id, agent_name = identite
                elif type_msg == "metrics":
                    if agent_id is None:
                        envoyer_json(sock, {"code": 401, "msg": "Non authentifié"})
                    else:
                        enregistrer_mesures(sock, agent_id, agent_name, message)
                else:
                    envoyer_json(sock, {"code": 400, "msg": "Type de message inconnu"})

    except (AuthRefusee, ConnectionResetError):
        # Mauvais identifiants ou agent parti brutalement : on ferme simplement
        pass
    finally:
        sock.close()
        print(f"Déconnexion de {adresse}")


def demarrer_serveur():
    """Lance la surveillance, puis accepte les connexions."""
    SurveillantAgents(intervalle=10).start()
    print("Surveillance des agents active...")

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as serveur:
        # Permet de relancer le serveur tout de suite sans attendre la libération du port
        serveur.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        serveur.bind((HOST, PORT))
        serveur.listen()
        print(f"Serveur TCP en écoute sur {HOST}:{PORT}...")

        while True:
            sock, adresse = serveur.accept()
            threading.Thread(target=gerer_client, args=(sock, adresse), daemon=True).start()


if __name__ == "__main__":
    demarrer_serveur()
