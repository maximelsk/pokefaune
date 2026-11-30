import os

import psycopg
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from psycopg.rows import dict_row

load_dotenv()
app = FastAPI(title="Pokefaune")


def get_conn():
    return psycopg.connect(
        host=os.environ["DB_HOST"],
        port=os.environ.get("DB_PORT", "5432"),
        dbname=os.environ.get("DB_NAME", "postgres"),
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        sslmode="require",
        row_factory=dict_row,
    )


@app.get("/api/groupes")
def groupes():
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT DISTINCT groupe FROM observations_montmorency "
            "WHERE groupe IS NOT NULL ORDER BY groupe"
        ).fetchall()
    return [r["groupe"] for r in rows]


@app.get("/api/observations")
def observations(groupe: str | None = None, limit: int = 3000):
    sql = """
        SELECT fid, nom_francais, species, groupe, event_date, toponyme,
               decimal_latitude AS lat, decimal_longitude AS lon
        FROM observations_montmorency
        WHERE decimal_latitude IS NOT NULL AND decimal_longitude IS NOT NULL
    """
    params = []
    if groupe:
        sql += " AND groupe = %s"
        params.append(groupe)
    sql += " ORDER BY event_date DESC NULLS LAST LIMIT %s"
    params.append(min(limit, 10000))

    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()

    features = []
    for r in rows:
        features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
                "properties": {
                    "nom": r["nom_francais"] or r["species"] or "Espèce inconnue",
                    "species": r["species"],
                    "groupe": r["groupe"],
                    "date": str(r["event_date"]) if r["event_date"] else None,
                    "lieu": r["toponyme"],
                },
            }
        )
    return {"type": "FeatureCollection", "features": features}


PAGE = """<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Pokefaune - Observations</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<link rel="stylesheet" href="https://unpkg.com/leaflet.markercluster@1.5.3/dist/MarkerCluster.css">
<link rel="stylesheet" href="https://unpkg.com/leaflet.markercluster@1.5.3/dist/MarkerCluster.Default.css">
<style>
  html, body { height: 100%; margin: 0; font-family: system-ui, sans-serif; }
  #bar { padding: 10px 14px; background: #1f6f4a; color: #fff; display: flex; gap: 12px; align-items: center; }
  #bar h1 { font-size: 18px; margin: 0; }
  #bar select { padding: 4px 8px; }
  #compte { margin-left: auto; font-size: 14px; }
  #map { height: calc(100% - 46px); }
</style>
</head>
<body>
<div id="bar">
  <h1>Pokefaune</h1>
  <select id="filtre"><option value="">Tous les groupes</option></select>
  <span id="compte"></span>
</div>
<div id="map"></div>

<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<script src="https://unpkg.com/leaflet.markercluster@1.5.3/dist/leaflet.markercluster.js"></script>
<script>
const map = L.map("map").setView([48.99, 2.34], 12);
L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 19,
  attribution: "&copy; OpenStreetMap"
}).addTo(map);

let couche = null;

function esc(s) {
  const d = document.createElement("div");
  d.textContent = s == null ? "" : String(s);
  return d.innerHTML;
}

async function charger(groupe) {
  const url = "/api/observations" + (groupe ? "?groupe=" + encodeURIComponent(groupe) : "");
  const data = await (await fetch(url)).json();
  if (couche) map.removeLayer(couche);
  couche = L.markerClusterGroup();
  L.geoJSON(data, {
    onEachFeature: (f, layer) => {
      const p = f.properties;
      layer.bindPopup(
        "<b>" + esc(p.nom) + "</b><br><i>" + esc(p.species) + "</i><br>" +
        "Groupe : " + esc(p.groupe) + "<br>" +
        "Date : " + esc(p.date) + "<br>" +
        "Lieu : " + esc(p.lieu)
      );
      couche.addLayer(layer);
    }
  });
  map.addLayer(couche);
  document.getElementById("compte").textContent = data.features.length + " observations";
  if (data.features.length) map.fitBounds(couche.getBounds().pad(0.1));
}

async function init() {
  const groupes = await (await fetch("/api/groupes")).json();
  const sel = document.getElementById("filtre");
  groupes.forEach(g => {
    const o = document.createElement("option");
    o.value = g; o.textContent = g;
    sel.appendChild(o);
  });
  sel.addEventListener("change", () => charger(sel.value));
  charger("");
}
init();
</script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
def accueil():
    return PAGE