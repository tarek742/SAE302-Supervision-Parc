"""Requêtes PostgreSQL de l'interface web."""
import os

import psycopg
from psycopg.rows import dict_row

# Mêmes valeurs que les DEFAULT de la table thresholds
SEUILS_PAR_DEFAUT = {
    "cpu_crit": 90,
    "ram_crit": 95,
    "disk_crit": 95,
    "offline_after_s": 60,
}


def get_connection():
    return psycopg.connect(
        host=os.getenv("DB_HOST", "127.0.0.1"),
        port=os.getenv("DB_PORT", "5432"),
        dbname=os.getenv("DB_NAME", "sae_supervision"),
        user=os.getenv("DB_USER", "sae_app"),
        password=os.getenv("DB_PASSWORD", ""),
        row_factory=dict_row,
        connect_timeout=5,
    )


def get_user(username):
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT id, username, password_hash, role FROM users WHERE username = %s",
            (username,),
        )
        return cur.fetchone()


# Dernière mesure de chaque agent (LATERAL + index agent_id, ts DESC),
# seuils par défaut si l'agent n'a pas de ligne dans thresholds,
# hors ligne si last_seen est plus vieux que offline_after_s.
REQUETE_TABLEAU_DE_BORD = """
SELECT
    a.id, a.agent_name, a.hostname, a.last_seen,
    m.ts AS derniere_mesure, m.cpu_pct, m.ram_pct, m.disk_pct,
    COALESCE(t.cpu_crit,        %(cpu_crit)s)        AS cpu_crit,
    COALESCE(t.ram_crit,        %(ram_crit)s)        AS ram_crit,
    COALESCE(t.disk_crit,       %(disk_crit)s)       AS disk_crit,
    COALESCE(t.offline_after_s, %(offline_after_s)s) AS offline_after_s,
    (a.last_seen IS NULL
     OR a.last_seen < NOW() - make_interval(
            secs => COALESCE(t.offline_after_s, %(offline_after_s)s))
    ) AS hors_ligne
FROM agents a
LEFT JOIN LATERAL (
    SELECT ts, cpu_pct, ram_pct, disk_pct
    FROM measures
    WHERE agent_id = a.id
    ORDER BY ts DESC
    LIMIT 1
) m ON TRUE
LEFT JOIN thresholds t ON t.agent_id = a.id
ORDER BY a.agent_name
"""


def get_tableau_de_bord():
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(REQUETE_TABLEAU_DE_BORD, SEUILS_PAR_DEFAUT)
        return cur.fetchall()


def get_agent(agent_id):
    requete = REQUETE_TABLEAU_DE_BORD.replace(
        "ORDER BY a.agent_name", "WHERE a.id = %(agent_id)s"
    )
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(requete, {**SEUILS_PAR_DEFAUT, "agent_id": agent_id})
        return cur.fetchone()


def enregistrer_seuils(agent_id, cpu_crit, ram_crit, disk_crit, offline_after_s):
    # Crée la ligne si l'agent n'a pas encore de seuils, la met à jour sinon
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO thresholds (agent_id, cpu_crit, ram_crit, disk_crit, offline_after_s)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (agent_id) DO UPDATE SET
                cpu_crit        = EXCLUDED.cpu_crit,
                ram_crit        = EXCLUDED.ram_crit,
                disk_crit       = EXCLUDED.disk_crit,
                offline_after_s = EXCLUDED.offline_after_s
            """,
            (agent_id, cpu_crit, ram_crit, disk_crit, offline_after_s),
        )


# Période affichée -> taille des tranches pour regrouper les mesures (~300 points max)
PERIODES = {
    "1h": ("1 hour", "1 minute"),
    "24h": ("24 hours", "5 minutes"),
    "7j": ("7 days", "30 minutes"),
}


def get_serie(agent_id, periode):
    duree, tranche = PERIODES[periode]
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT date_bin(%(tranche)s::interval, ts, TIMESTAMPTZ '2000-01-01') AS t,
                   AVG(cpu_pct) AS cpu, AVG(ram_pct) AS ram, AVG(disk_pct) AS disk
            FROM measures
            WHERE agent_id = %(agent_id)s AND ts >= NOW() - %(duree)s::interval
            GROUP BY t
            ORDER BY t
            """,
            {"agent_id": agent_id, "duree": duree, "tranche": tranche},
        )
        return cur.fetchall()


def get_statistiques(agent_id, periode):
    duree, _ = PERIODES[periode]
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT COUNT(*) AS nb,
                   AVG(cpu_pct)  AS cpu_moy,  MIN(cpu_pct)  AS cpu_min,  MAX(cpu_pct)  AS cpu_max,
                   AVG(ram_pct)  AS ram_moy,  MIN(ram_pct)  AS ram_min,  MAX(ram_pct)  AS ram_max,
                   AVG(disk_pct) AS disk_moy, MIN(disk_pct) AS disk_min, MAX(disk_pct) AS disk_max
            FROM measures
            WHERE agent_id = %s AND ts >= NOW() - %s::interval
            """,
            (agent_id, duree),
        )
        return cur.fetchone()


def get_historique(agent_id, limite=100):
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT ts, cpu_pct, ram_pct, disk_pct, net_sent_bytes, net_recv_bytes
            FROM measures
            WHERE agent_id = %s
            ORDER BY ts DESC
            LIMIT %s
            """,
            (agent_id, limite),
        )
        return cur.fetchall()
