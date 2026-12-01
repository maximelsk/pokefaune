import os

import psycopg
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from psycopg.rows import dict_row

load_dotenv()
app = FastAPI(title="PokéBio")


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
    # "nb" = nombre d'observations de l'espèce dans la base (sert au badge de rareté)
    sql = """
        SELECT fid, nom_francais, species, groupe, event_date, toponyme,
               decimal_latitude AS lat, decimal_longitude AS lon,
               COUNT(*) OVER (PARTITION BY species) AS nb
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
                    "nb": r["nb"],
                },
            }
        )
    return {"type": "FeatureCollection", "features": features}


PAGE = r"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PokéBio - Observations</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<link rel="stylesheet" href="https://unpkg.com/leaflet.markercluster@1.5.3/dist/MarkerCluster.css">
<link rel="stylesheet" href="https://unpkg.com/leaflet.markercluster@1.5.3/dist/MarkerCluster.Default.css">
<style>
  :root {
    --vert: #12402b;
    --vert-clair: #e3ecdc;
    --orange: #d9731a;
    --fond: #f6f3ee;
    --carte: #fbfaf7;
  }
  html, body { height: 100%; margin: 0; font-family: system-ui, "Segoe UI", sans-serif; }
  #bar { padding: 10px 14px; background: var(--vert); color: #fff; display: flex; gap: 12px; align-items: center; }
  #bar h1 { font-size: 19px; margin: 0; }
  #bar select { padding: 4px 8px; border-radius: 8px; border: 0; }
  #compte { margin-left: auto; font-size: 14px; }
  #map { height: calc(100% - 46px); }

  /* --- Popup façon fiche espèce --- */
  .fiche .leaflet-popup-content-wrapper {
    padding: 0; border-radius: 20px; overflow: hidden;
    background: var(--fond); box-shadow: 0 8px 28px rgba(0,0,0,.28);
  }
  .fiche .leaflet-popup-content { margin: 0; width: 310px !important; }
  .fiche .leaflet-popup-tip { background: var(--fond); }
  .fiche a.leaflet-popup-close-button {
    top: 8px; right: 8px; width: 26px; height: 26px; line-height: 24px;
    background: rgba(255,255,255,.85); border-radius: 50%; color: var(--vert);
    text-align: center; padding: 0; font-size: 18px; z-index: 5;
  }
  .f-scroll { max-height: 420px; overflow-y: auto; }
  .f-photo { position: relative; height: 170px; background: var(--vert-clair); }
  .f-photo img { width: 100%; height: 100%; object-fit: cover; display: block; }
  .f-photo .ph { height: 100%; display: flex; align-items: center; justify-content: center; font-size: 56px; }
  .f-badge {
    position: absolute; top: 10px; left: 10px; padding: 4px 11px; border-radius: 999px;
    color: #fff; font-weight: 700; font-size: 12px; border: 2px solid #fff;
  }
  .f-badge.commun { background: #3f8f5b; }
  .f-badge.peu { background: var(--orange); }
  .f-badge.rare { background: #b3402e; }
  .f-corps { padding: 12px 12px 4px; }
  .f-carte { background: var(--carte); border-radius: 16px; padding: 12px 14px; margin-bottom: 10px; box-shadow: 0 1px 4px rgba(0,0,0,.06); }
  .f-nom { margin: 0; font-size: 22px; line-height: 1.15; color: var(--vert); font-weight: 800; }
  .f-sci { margin: 2px 0 8px; font-style: italic; color: var(--vert); font-size: 15px; }
  .f-chips { display: flex; flex-wrap: wrap; gap: 6px; padding-top: 8px; border-top: 1px solid #d9d6cf; }
  .f-chip { background: var(--vert-clair); color: var(--vert); border-radius: 999px; padding: 4px 10px; font-size: 12px; }
  .f-chip b { font-weight: 700; }
  .f-texte { margin: 10px 0 0; font-size: 13px; line-height: 1.45; color: #2b3a31; }
  .f-section { display: flex; gap: 10px; align-items: flex-start; }
  .f-ico { flex: 0 0 38px; height: 38px; border-radius: 10px; background: var(--vert-clair); display: flex; align-items: center; justify-content: center; font-size: 20px; }
  .f-section .barre { width: 3px; align-self: stretch; background: var(--orange); border-radius: 2px; }
  .f-section h3 { margin: 0 0 3px; font-size: 15px; color: var(--vert); }
  .f-section p { margin: 0; font-size: 12.5px; line-height: 1.4; color: #2b3a31; }
  .f-source { text-align: center; font-size: 11px; font-style: italic; color: #4f5d54; padding: 0 12px 12px; }
  .f-source a { color: var(--vert); }
  .f-attente { color: #7a857e; font-style: italic; }
</style>
</head>
<body>
<div id="bar">
  <h1>🍃 PokéBio</h1>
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

/* ---------- Wikipédia (photo + description) ---------- */
const cacheWiki = new Map();

async function resume(titre) {
  const url = "https://fr.wikipedia.org/api/rest_v1/page/summary/" +
              encodeURIComponent(titre.replace(/ /g, "_")) + "?redirect=true";
  try {
    const r = await fetch(url);
    if (!r.ok) return null;
    const d = await r.json();
    if (d.type === "disambiguation" || !d.extract) return null;
    return {
      texte: d.extract,
      img: d.thumbnail ? d.thumbnail.source : null,
      url: d.content_urls ? d.content_urls.desktop.page : null
    };
  } catch (e) {
    return null;
  }
}

async function wiki(p) {
  const cle = p.species || p.nom;
  if (cacheWiki.has(cle)) return cacheWiki.get(cle);
  // 1) nom scientifique, 2) nom français en secours
  let res = p.species ? await resume(p.species) : null;
  if (!res && p.nom) res = await resume(p.nom);
  cacheWiki.set(cle, res);
  return res;
}

function court(t, n) {
  if (!t) return "";
  if (t.length <= n) return t;
  const coupe = t.slice(0, n);
  const i = coupe.lastIndexOf(". ");
  return i > 120 ? coupe.slice(0, i + 1) : coupe.replace(/\s+\S*$/, "") + "…";
}

/* ---------- Rareté (d'après le nombre d'observations dans la base) ---------- */
function rarete(nb) {
  if (nb >= 50) return { cls: "commun", txt: "Commun" };
  if (nb >= 10) return { cls: "peu", txt: "Peu commun" };
  return { cls: "rare", txt: "Rare" };
}

/* ---------- Construction de la fiche ---------- */
function fiche(p, w, chargement) {
  const r = rarete(p.nb || 0);
  const photo = w && w.img
    ? '<img src="' + esc(w.img) + '" alt="' + esc(p.nom) + '">'
    : '<div class="ph">🌿</div>';

  let desc;
  if (chargement) desc = '<span class="f-attente">Chargement de la description…</span>';
  else if (w) desc = esc(court(w.texte, 320));
  else desc = '<span class="f-attente">Aucune fiche Wikipédia trouvée pour cette espèce.</span>';

  const obs = [];
  if (p.date) obs.push("Observée le " + esc(p.date));
  if (p.lieu) obs.push(esc(p.lieu));
  const obsTxt = obs.join(" — ") + (p.nb ? "<br>" + p.nb + " observation" + (p.nb > 1 ? "s" : "") + " dans la base" : "");

  const source = w && w.url
    ? 'Source : <a href="' + esc(w.url) + '" target="_blank" rel="noopener">Wikipédia</a> / GBIF'
    : "Source : GBIF";

  return (
    '<div class="f-scroll">' +
      '<div class="f-photo">' + photo +
        '<span class="f-badge ' + r.cls + '">' + r.txt + '</span></div>' +
      '<div class="f-corps">' +
        '<div class="f-carte">' +
          '<h2 class="f-nom">' + esc(p.nom) + '</h2>' +
          '<div class="f-sci">' + esc(p.species) + '</div>' +
          '<div class="f-chips">' +
            '<span class="f-chip"><b>Groupe :</b> ' + esc(p.groupe || "—") + '</span>' +
            (p.date ? '<span class="f-chip"><b>Vue le :</b> ' + esc(p.date) + '</span>' : '') +
          '</div>' +
          '<p class="f-texte">' + desc + '</p>' +
        '</div>' +
        '<div class="f-carte f-section">' +
          '<div class="f-ico">🔭</div><div class="barre"></div>' +
          '<div><h3>Observation</h3><p>' + obsTxt + '</p></div>' +
        '</div>' +
      '</div>' +
      '<div class="f-source">' + source + '</div>' +
    '</div>'
  );
}

/* ---------- Carte et données ---------- */
async function charger(groupe) {
  const url = "/api/observations" + (groupe ? "?groupe=" + encodeURIComponent(groupe) : "");
  const data = await (await fetch(url)).json();
  if (couche) map.removeLayer(couche);
  couche = L.markerClusterGroup();
  L.geoJSON(data, {
    onEachFeature: (f, layer) => {
      const p = f.properties;
      layer.bindPopup(fiche(p, null, true), { className: "fiche", maxWidth: 310, minWidth: 310 });
      layer.on("popupopen", async () => {
        const w = await wiki(p);
        layer.setPopupContent(fiche(p, w, false));
      });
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
