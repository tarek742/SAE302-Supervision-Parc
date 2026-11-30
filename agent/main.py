#!/usr/bin/python3
from reseau import envoyer_donnees
import argparse, os, dotenv, getpass

dotenv.load_dotenv()  # Charger les variables d'environnement depuis le fichier .env

parser = argparse.ArgumentParser()
parser.add_argument("--host", default="127.0.0.1", help="Adresse IP du serveur")
parser.add_argument("--port", type=int, default=8080, help="Port du serveur")
parser.add_argument("--name", help="Nom de l'agent")
parser.add_argument("--secret", action="store_true", help="Demander le secret de manière masquée")
parser.add_argument("--simuler", action="store_true", help="Simuler les métriques au lieu de les récupérer réellement")

args = parser.parse_args()

nom_env = os.getenv("AGENT_NAME")
nom_agent = args.name or nom_env

if args.secret or (args.name and args.name != nom_env):
    # Si --secret est demandé OU si on précise un nom différent de celui du .env
    secret = getpass.getpass(f"Secret pour {nom_agent} : ")
else:
    # Cas par défaut : on utilise les valeurs du .env
    secret = os.getenv("AGENT_SECRET")

if __name__ == "__main__":
    try:
        envoyer_donnees(simuler=args.simuler, nom=nom_agent, secret=secret, host=args.host, port=args.port)
    except KeyboardInterrupt:
        print("\n[AGENT] Arrêt demandé par l'utilisateur (Ctrl+C).")