"""Enregistrement d'un agent de supervision (hachage argon2 du secret)."""
import os
import socket
import sys
from getpass import getpass

import psycopg
from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from security import hash_secret

RACINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(os.path.join(RACINE, ".env"))


def main():
    agent_name = input("Nom de l'agent : ").strip()
    if not agent_name:
        print("Nom vide.")
        return

    hostname_defaut = socket.gethostname()
    hostname = input(f"Hostname [{hostname_defaut}] : ").strip() or hostname_defaut

    secret = getpass("Secret partage : ")
    if len(secret) < 8:
        print("Secret trop court (8 caracteres minimum).")
        return
    if secret != getpass("Confirmez : "):
        print("Les secrets ne correspondent pas.")
        return

    with psycopg.connect(
        host=os.getenv("DB_HOST", "127.0.0.1"),
        port=int(os.getenv("DB_PORT", "5432")),
        dbname=os.getenv("DB_NAME", "sae_supervision"),
        user=os.getenv("DB_USER", "sae_app"),
        password=os.getenv("DB_PASSWORD", ""),
    ) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO agents (agent_name, secret_hash, hostname) VALUES (%s, %s, %s)",
            (agent_name, hash_secret(secret), hostname),
        )

    print(f"Agent « {agent_name} » (hostname: {hostname}) enregistre.")


if __name__ == "__main__":
    main()
