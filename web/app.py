"""Interface web de supervision (Flask)."""
import os
import sys
from datetime import datetime, timezone
from functools import wraps

import psycopg
from dotenv import load_dotenv
from flask import Flask, abort, flash, jsonify, redirect, render_template, request, session, url_for

RACINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RACINE)
from db.security import verify_secret  # noqa: E402

import requetes  # noqa: E402

load_dotenv(os.path.join(RACINE, ".env"))

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY")
if not app.secret_key:
    raise RuntimeError("FLASK_SECRET_KEY manquant dans le .env")
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

RAFRAICHISSEMENT_S = 10


def login_required(vue):
    @wraps(vue)
    def wrapper(*args, **kwargs):
        if "user_id" not in session:
            flash("Veuillez vous connecter.", "info")
            return redirect(url_for("login"))
        return vue(*args, **kwargs)
    return wrapper


def admin_required(vue):
    @wraps(vue)
    def wrapper(*args, **kwargs):
        if session.get("role") != "admin":
            abort(403)
        return vue(*args, **kwargs)
    return wrapper


def lire_nombre(formulaire, champ, minimum, maximum, entier=False):
    """Renvoie la valeur du champ, ou None si elle est absente, invalide ou hors bornes."""
    try:
        valeur = int(formulaire[champ]) if entier else float(formulaire[champ].replace(",", "."))
    except (KeyError, ValueError):
        return None
    return valeur if minimum <= valeur <= maximum else None


METRIQUES = (("cpu_pct", "cpu_crit"), ("ram_pct", "ram_crit"), ("disk_pct", "disk_crit"))


def ajouter_alertes(agent):
    """Ajoute agent["alertes"] : les métriques au-dessus de leur seuil.

    Pas d'alerte pour une machine hors ligne : sa dernière mesure n'est plus actuelle.
    """
    agent["alertes"] = set()
    if agent["hors_ligne"] or agent["derniere_mesure"] is None:
        return agent
    for mesure, seuil in METRIQUES:
        if agent[mesure] >= agent[seuil]:
            agent["alertes"].add(mesure)
    return agent


@app.template_filter("il_y_a")
def il_y_a(date):
    if date is None:
        return "jamais"
    s = int((datetime.now(timezone.utc) - date).total_seconds())
    if s < 60:
        return f"il y a {max(s, 0)} s"
    if s < 3600:
        return f"il y a {s // 60} min"
    if s < 86400:
        return f"il y a {s // 3600} h"
    return f"il y a {s // 86400} j"


@app.template_filter("heure")
def heure(date):
    return date.astimezone().strftime("%d/%m %H:%M:%S")


@app.template_filter("debit")
def debit(octets):
    if octets < 1024 * 1024:
        return f"{octets / 1024:.1f} Ko"
    return f"{octets / (1024 * 1024):.1f} Mo"


@app.route("/")
def index():
    return redirect(url_for("dashboard"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return render_template("login.html")

    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    if not username or not password:
        flash("Identifiant et mot de passe obligatoires.", "error")
        return render_template("login.html"), 400

    try:
        user = requetes.get_user(username)
    except psycopg.OperationalError:
        flash("Base de données indisponible, réessayez plus tard.", "error")
        return render_template("login.html"), 503

    # Même message dans les deux cas pour ne pas révéler les identifiants existants
    if user is None or not verify_secret(user["password_hash"], password):
        flash("Identifiant ou mot de passe incorrect.", "error")
        return render_template("login.html", username=username), 401

    session.clear()
    session["user_id"] = user["id"]
    session["username"] = user["username"]
    session["role"] = user["role"]
    return redirect(url_for("dashboard"))


@app.route("/logout")
def logout():
    session.clear()
    flash("Vous êtes déconnecté.", "info")
    return redirect(url_for("login"))


@app.route("/dashboard")
@login_required
def dashboard():
    try:
        agents = [ajouter_alertes(a) for a in requetes.get_tableau_de_bord()]
    except psycopg.OperationalError:
        flash("Base de données indisponible, réessayez plus tard.", "error")
        agents = []

    return render_template(
        "dashboard.html",
        agents=agents,
        nb_en_ligne=sum(1 for a in agents if not a["hors_ligne"]),
        nb_alertes=sum(1 for a in agents if a["alertes"]),
        rafraichissement=RAFRAICHISSEMENT_S,
    )


@app.route("/agent/<int:agent_id>")
@login_required
def historique(agent_id):
    try:
        agent = requetes.get_agent(agent_id)
        if agent is None:
            abort(404)
        ajouter_alertes(agent)
        mesures = requetes.get_historique(agent_id)
    except psycopg.OperationalError:
        flash("Base de données indisponible, réessayez plus tard.", "error")
        return redirect(url_for("dashboard"))

    return render_template("historique.html", agent=agent, mesures=mesures)


def arrondi(valeur):
    return None if valeur is None else round(float(valeur), 1)


@app.route("/api/agent/<int:agent_id>/mesures")
@login_required
def api_mesures(agent_id):
    periode = request.args.get("periode", "1h")
    if periode not in requetes.PERIODES:
        return jsonify(erreur="Période invalide (1h, 24h ou 7j)."), 400

    try:
        agent = requetes.get_agent(agent_id)
        if agent is None:
            return jsonify(erreur="Agent introuvable."), 404
        serie = requetes.get_serie(agent_id, periode)
        stats = requetes.get_statistiques(agent_id, periode)
    except psycopg.OperationalError:
        return jsonify(erreur="Base de données indisponible."), 503

    format_date = "%H:%M" if periode == "1h" else "%d/%m %H:%M"
    return jsonify(
        periode=periode,
        etiquettes=[p["t"].astimezone().strftime(format_date) for p in serie],
        cpu=[arrondi(p["cpu"]) for p in serie],
        ram=[arrondi(p["ram"]) for p in serie],
        disk=[arrondi(p["disk"]) for p in serie],
        seuils={m: float(agent[f"{m}_crit"]) for m in ("cpu", "ram", "disk")},
        nb_mesures=stats["nb"],
        stats={
            m: {k: arrondi(stats[f"{m}_{k}"]) for k in ("moy", "min", "max")}
            for m in ("cpu", "ram", "disk")
        },
    )


@app.route("/agent/<int:agent_id>/seuils", methods=["GET", "POST"])
@login_required
@admin_required
def seuils(agent_id):
    try:
        agent = requetes.get_agent(agent_id)
    except psycopg.OperationalError:
        flash("Base de données indisponible, réessayez plus tard.", "error")
        return redirect(url_for("dashboard"))
    if agent is None:
        abort(404)

    if request.method == "GET":
        return render_template("seuils.html", agent=agent, valeurs=agent)

    valeurs = {
        "cpu_crit": lire_nombre(request.form, "cpu_crit", 0, 100),
        "ram_crit": lire_nombre(request.form, "ram_crit", 0, 100),
        "disk_crit": lire_nombre(request.form, "disk_crit", 0, 100),
        "offline_after_s": lire_nombre(request.form, "offline_after_s", 10, 86400, entier=True),
    }
    if None in valeurs.values():
        flash("Valeurs invalides : pourcentages entre 0 et 100, délai entre 10 et 86400 s.", "error")
        saisie = {champ: request.form.get(champ, "") for champ in valeurs}
        return render_template("seuils.html", agent=agent, valeurs=saisie), 400

    try:
        requetes.enregistrer_seuils(agent_id, **valeurs)
    except psycopg.OperationalError:
        flash("Base de données indisponible, réessayez plus tard.", "error")
        return render_template("seuils.html", agent=agent, valeurs=valeurs), 503

    flash(f"Seuils de {agent['agent_name']} enregistrés.", "info")
    return redirect(url_for("historique", agent_id=agent_id))


@app.errorhandler(403)
def acces_refuse(erreur):
    return render_template("erreur.html", titre="Accès refusé",
                           message="Cette action est réservée aux administrateurs."), 403


@app.errorhandler(404)
def page_introuvable(erreur):
    return render_template("erreur.html", titre="Page introuvable",
                           message="Cette page ou cette machine n'existe pas."), 404


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=os.getenv("FLASK_DEBUG") == "1")
