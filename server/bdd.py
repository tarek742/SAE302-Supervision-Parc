"""Gestion de la connexion PostgreSQL pour le serveur"""

import os
import psycopg


def connecter_bdd():
    """Ouvre une connexion à la base à partir du .env."""
    return psycopg.connect(
        host=os.getenv("DB_HOST", "127.0.0.1"),
        port=int(os.getenv("DB_PORT", "5432")),
        dbname=os.getenv("DB_NAME", "sae_supervision"),
        user=os.getenv("DB_USER", "sae_app"),
        password=os.getenv("DB_PASSWORD", ""),
        connect_timeout=5,
    )


def assurer_connexion(conn):
    """Réutilise la connexion si elle est encore bonne, sinon en rouvre une."""
    if conn is None or conn.closed or conn.broken:
        return connecter_bdd()
    return conn


def fermer_connexion(conn):
    """Ferme la connexion sans faire planter le programme si elle est déjà coupée."""
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass
