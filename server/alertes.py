"""Vérification des seuils, surveillance des silences et envoi webhook Discord"""

import json
import os
import threading
import time
import urllib.error
import urllib.request

from bdd import assurer_connexion, fermer_connexion

WEBHOOK_URL = os.getenv("WEBHOOK_URL", "").strip()
SEUILS_PAR_DEFAUT = {"CPU": 90.0, "RAM": 95.0, "Disque": 95.0}

etats_alertes = {}
verrou_alertes = threading.Lock()


def etat_de(agent_name):
    """Retourne l'état d'alerte de l'agent (à appeler avec verrou_alertes pris)."""
    return etats_alertes.setdefault(
        agent_name,
        {"hors_ligne": False, "CPU": False, "RAM": False, "Disque": False},
    )


def envoyer_webhook(message):
    """Affiche l'alerte dans le terminal et l'envoie sur Discord si l'URL est configurée."""
    print(f"[ALERTE] {message}")
    if not WEBHOOK_URL:
        return

    req = urllib.request.Request(
        WEBHOOK_URL,
        data=json.dumps({"content": message}).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "User-Agent": "SAE302-Supervision/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5):
            pass
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        print(f"[WEBHOOK] Erreur d'envoi : {e}")


def verifier_seuils_agent(cur, agent_id, agent_name, valeurs):
    """Compare CPU/RAM/Disque aux seuils de l'agent et renvoie les alertes à envoyer.

    On ne renvoie un message que quand l'état change, pour éviter le spam.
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

    messages = []
    with verrou_alertes:
        etat = etat_de(agent_name)
        for nom_res, valeur in valeurs.items():
            seuil = limites[nom_res]
            en_alerte = valeur >= seuil  # >= comme sur le site Web

            if en_alerte and not etat[nom_res]:
                etat[nom_res] = True
                messages.append(
                    f"ALERTE SEUIL ({nom_res}) : {agent_name} est à {valeur:.1f} % (seuil : {seuil:.0f} %)."
                )
            elif not en_alerte and etat[nom_res]:
                etat[nom_res] = False
                messages.append(
                    f"RETOUR À LA NORMALE ({nom_res}) : {agent_name} est redescendu à {valeur:.1f} % (seuil : {seuil:.0f} %)."
                )

    return messages


class SurveillantAgents(threading.Thread):
    """Thread qui détecte les agents devenus silencieux et ceux qui reviennent."""

    def __init__(self, intervalle=10):
        super().__init__(daemon=True)
        self.intervalle = intervalle
        self.conn = None

    def lire_silences(self):
        """Récupère (nom, délai max, secondes depuis la dernière mesure) pour chaque agent."""
        self.conn = assurer_connexion(self.conn)
        with self.conn.transaction():
            with self.conn.cursor() as cur:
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
        while True:
            time.sleep(self.intervalle)
            try:
                agents = self.lire_silences()
            except Exception as e:
                print(f"[SURVEILLANCE] Erreur BDD : {e}")
                fermer_connexion(self.conn)
                self.conn = None
                continue

            for agent_name, delai_max, silence_s in agents:
                hors_ligne = silence_s > delai_max
                notif = None

                with verrou_alertes:
                    etat = etat_de(agent_name)
                    if hors_ligne and not etat["hors_ligne"]:
                        etat["hors_ligne"] = True
                        notif = (
                            f"AGENT HORS LIGNE : {agent_name} ne répond plus depuis {int(silence_s)} s (limite : {delai_max} s)."
                        )
                    elif not hors_ligne and etat["hors_ligne"]:
                        etat["hors_ligne"] = False
                        notif = f"AGENT EN LIGNE : {agent_name} est revenu."

                if notif:
                    envoyer_webhook(notif)
