#!/usr/bin/python3
import json
import os
import socket
import time
from collecte import recuperer_metrique, simulation_metrique


def envoyer_donnees(simuler, nom, secret, host="127.0.0.1", port=8080, delai_reconnexion=5):
    """
    Établit une connexion TCP persistante avec le serveur, authentifie l'agent,
    puis envoie périodiquement les métriques système au format JSON.
    Gère la reconnexion automatique et l'arrêt propre via Ctrl+C.
    """
    s = None
    try:
        while True:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(15.0)  # > 10s pour laisser le temps à la collecte de se terminer

            try:
                s.connect((host, port))
                print(f"[RESEAU] Connecté au serveur {host}:{port}")

                # 1. Phase d'authentification obligatoire
                json_auth = json.dumps({"type": "auth", "agent_name": nom, "secret": secret}) + "\n"
                s.sendall(json_auth.encode("utf-8"))

                reponse_brute = s.recv(1024).decode("utf-8").strip()
                if not reponse_brute:
                    print("[RESEAU] Le serveur a fermé la connexion pendant l'authentification.")
                    s.close()
                    s = None
                    time.sleep(delai_reconnexion)
                    continue

                reponse_auth = json.loads(reponse_brute)
                if reponse_auth.get("code") != 200:
                    print(f"[ERREUR AUTH] Rejet du serveur ({reponse_auth.get('code')}) : {reponse_auth.get('msg')}")
                    return  # Arrêt propre si identifiants invalides (401)

                print(f"[RESEAU] Authentification réussie pour « {nom} ».")

            except (socket.error, OSError, json.JSONDecodeError) as e:
                print(f"[RESEAU] Échec de connexion ou d'auth ({e}). Nouvelle tentative dans {delai_reconnexion}s...")
                if s:
                    s.close()
                    s = None
                time.sleep(delai_reconnexion)
                continue

            # 2. Boucle d'envoi des métriques (cadencée à 10s par collecte.py)
            while True:
                try:
                    if simuler:
                        metriques = simulation_metrique()
                    else:
                        metriques = recuperer_metrique()

                    message = (json.dumps(metriques) + "\n").encode("utf-8")
                    s.sendall(message)

                    reponse = s.recv(1024)
                    if not reponse:
                        print("[RESEAU] Connexion fermée par le serveur.")
                        break
                    print(f"[RESEAU] Réponse du serveur : {reponse.decode('utf-8').strip()}")

                except (socket.error, OSError) as e:
                    print(f"[RESEAU] Perte de connexion lors de l'envoi : {e}")
                    break

            if s:
                s.close()
                s = None
            time.sleep(delai_reconnexion)

    except KeyboardInterrupt:
        print("\n[AGENT] Arrêt demandé par l'utilisateur (Ctrl+C).")
    finally:
        if s:
            s.close()
            print("[RESEAU] Socket fermé proprement.")


if __name__ == "__main__":
    print("[ERREUR] Ce module doit être lancé via 'py agent/main.py'.")