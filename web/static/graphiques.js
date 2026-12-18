// Graphiques d'évolution de la page historique (Chart.js)
(function () {
  const conteneur = document.getElementById("graphiques");
  if (!conteneur) return;

  const COULEURS = { cpu: "#2563eb", ram: "#7c3aed", disk: "#d97706" };
  const NOMS = { cpu: "CPU", ram: "RAM", disk: "Disque" };
  const info = document.getElementById("info-graphique");
  let graphique = null;

  function courbe(cle, valeurs) {
    return {
      label: NOMS[cle],
      data: valeurs,
      borderColor: COULEURS[cle],
      backgroundColor: COULEURS[cle],
      borderWidth: 2,
      pointRadius: 0,
      tension: 0.25,
      spanGaps: false,
    };
  }

  function seuil(cle, valeur, nbPoints) {
    return {
      label: "Seuil " + NOMS[cle],
      data: Array(nbPoints).fill(valeur),
      borderColor: COULEURS[cle],
      borderWidth: 1,
      borderDash: [6, 4],
      pointRadius: 0,
    };
  }

  function afficherStats(stats) {
    for (const cle of ["cpu", "ram", "disk"]) {
      for (const k of ["moy", "min", "max"]) {
        const v = stats[cle][k];
        conteneur.querySelector(`[data-stat="${cle}-${k}"]`).textContent =
          v === null ? "–" : v.toFixed(1) + " %";
      }
    }
  }

  async function charger(periode) {
    info.textContent = "Chargement…";
    let donnees;
    try {
      const reponse = await fetch(`${conteneur.dataset.api}?periode=${periode}`);
      donnees = await reponse.json();
      if (!reponse.ok) throw new Error(donnees.erreur);
    } catch (e) {
      info.textContent = "Impossible de charger les données : " + e.message;
      return;
    }

    afficherStats(donnees.stats);
    const n = donnees.etiquettes.length;
    info.textContent = n
      ? `${donnees.nb_mesures} mesures sur la période, regroupées en ${n} points.`
      : "Aucune mesure sur cette période.";

    const jeux = ["cpu", "ram", "disk"].flatMap((cle) => [
      courbe(cle, donnees[cle]),
      seuil(cle, donnees.seuils[cle], n),
    ]);

    if (graphique) graphique.destroy();
    graphique = new Chart(document.getElementById("courbes"), {
      type: "line",
      data: { labels: donnees.etiquettes, datasets: jeux },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: false,
        interaction: { mode: "index", intersect: false },
        scales: {
          y: { min: 0, max: 100, ticks: { callback: (v) => v + " %" } },
          x: { ticks: { maxTicksLimit: 8, maxRotation: 0 } },
        },
        plugins: {
          legend: {
            labels: { filter: (item) => !item.text.startsWith("Seuil") },
          },
          tooltip: {
            filter: (item) => !item.dataset.label.startsWith("Seuil"),
            callbacks: { label: (c) => `${c.dataset.label} : ${c.parsed.y.toFixed(1)} %` },
          },
        },
      },
    });
  }

  for (const bouton of conteneur.querySelectorAll("[data-periode]")) {
    bouton.addEventListener("click", () => {
      conteneur.querySelector(".actif").classList.remove("actif");
      bouton.classList.add("actif");
      charger(bouton.dataset.periode);
    });
  }

  charger("1h");
})();
