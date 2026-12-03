import datetime
import os
from contextlib import asynccontextmanager

import psycopg
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from psycopg.rows import dict_row
from pydantic import BaseModel, Field, field_validator

load_dotenv()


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


# ---------------------------------------------------------------------------
# Table des observations ajoutées par les utilisateurs (créée au démarrage)
# Les noms de colonnes reprennent ceux de observations_montmorency pour
# pouvoir fusionner facilement les deux tables plus tard.
# ---------------------------------------------------------------------------
SQL_INIT = """
CREATE TABLE IF NOT EXISTS observations_utilisateurs (
    id SERIAL PRIMARY KEY,
    nom_francais TEXT NOT NULL,
    species TEXT,
    groupe TEXT,
    event_date DATE NOT NULL,
    decimal_latitude DOUBLE PRECISION NOT NULL,
    decimal_longitude DOUBLE PRECISION NOT NULL,
    commentaire TEXT,
    pseudo TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    geom GEOMETRY(Point, 4326)
);
-- Supabase expose les tables publiques via son API : on active la RLS pour
-- qu'elle ne soit pas accessible depuis l'extérieur. L'appli (utilisateur
-- postgres) n'est pas concernée.
ALTER TABLE observations_utilisateurs ENABLE ROW LEVEL SECURITY;
"""


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        with get_conn() as conn:
            conn.execute(SQL_INIT)
    except Exception as e:  # le site démarre quand même, on affiche l'erreur
        print("ATTENTION : création de la table utilisateurs impossible :", e)
    yield


app = FastAPI(title="PokéBio", lifespan=lifespan)


# ---------------------------------------------------------------------------
# Lecture des observations de référence (GBIF)
# ---------------------------------------------------------------------------
@app.get("/api/groupes")
def groupes():
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT DISTINCT groupe FROM observations_montmorency "
            "WHERE groupe IS NOT NULL ORDER BY groupe"
        ).fetchall()
    return [r["groupe"] for r in rows]


@app.get("/api/especes")
def especes():
    """Liste des espèces connues : sert aux suggestions du formulaire."""
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT DISTINCT ON (species) species, nom_francais, groupe
               FROM observations_montmorency
               WHERE species IS NOT NULL AND nom_francais IS NOT NULL
               ORDER BY species"""
        ).fetchall()
    return rows


@app.get("/api/observations")
def observations(groupe: str | None = None, limit: int = 3000):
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


# ---------------------------------------------------------------------------
# Observations ajoutées par les utilisateurs
# ---------------------------------------------------------------------------
class NouvelleObservation(BaseModel):
    nom_francais: str = Field(min_length=2, max_length=120)
    species: str | None = Field(default=None, max_length=120)
    groupe: str | None = Field(default=None, max_length=60)
    event_date: datetime.date
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    commentaire: str | None = Field(default=None, max_length=500)
    pseudo: str | None = Field(default=None, max_length=40)

    @field_validator("nom_francais", "species", "groupe", "commentaire", "pseudo")
    @classmethod
    def nettoyer(cls, v):
        if v is None:
            return None
        v = v.strip()
        return v or None

    @field_validator("event_date")
    @classmethod
    def pas_dans_le_futur(cls, v):
        if v > datetime.date.today():
            raise ValueError("La date ne peut pas être dans le futur.")
        return v


@app.post("/api/observations-utilisateurs", status_code=201)
def ajouter_observation(o: NouvelleObservation):
    with get_conn() as conn:
        row = conn.execute(
            """INSERT INTO observations_utilisateurs
                 (nom_francais, species, groupe, event_date,
                  decimal_latitude, decimal_longitude, commentaire, pseudo, geom)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s,
                       ST_SetSRID(ST_MakePoint(%s, %s), 4326))
               RETURNING id""",
            (
                o.nom_francais, o.species, o.groupe, o.event_date,
                o.latitude, o.longitude, o.commentaire, o.pseudo,
                o.longitude, o.latitude,
            ),
        ).fetchone()
    return {"id": row["id"], "message": "Observation enregistrée"}


@app.get("/api/observations-utilisateurs")
def observations_utilisateurs(limit: int = 2000):
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT u.id, u.nom_francais, u.species, u.groupe, u.event_date,
                      u.decimal_latitude AS lat, u.decimal_longitude AS lon,
                      u.commentaire, u.pseudo,
                      COUNT(*) OVER (PARTITION BY COALESCE(u.species, u.nom_francais))
                      + COALESCE((SELECT COUNT(*) FROM observations_montmorency m
                                  WHERE m.species = u.species), 0) AS nb
               FROM observations_utilisateurs u
               ORDER BY u.created_at DESC
               LIMIT %s""",
            (min(limit, 5000),),
        ).fetchall()

    features = []
    for r in rows:
        features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
                "properties": {
                    "id": r["id"],
                    "nom": r["nom_francais"],
                    "species": r["species"],
                    "groupe": r["groupe"],
                    "date": str(r["event_date"]),
                    "commentaire": r["commentaire"],
                    "pseudo": r["pseudo"],
                    "nb": r["nb"],
                    "utilisateur": True,
                },
            }
        )
    return {"type": "FeatureCollection", "features": features}


# ---------------------------------------------------------------------------
# Page web
# ---------------------------------------------------------------------------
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
  #bar { padding: 10px 14px; background: var(--vert); color: #fff; display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
  #bar h1 { font-size: 19px; margin: 0; }
  #bar select, #bar button { padding: 5px 10px; border-radius: 8px; border: 0; font-size: 14px; }
  #bar button { background: var(--orange); color: #fff; font-weight: 600; cursor: pointer; }
  #bar button.sec { background: #2d6a4a; }
  #compte { margin-left: auto; font-size: 14px; }
  #map { height: calc(100% - 50px); }

  #aide {
    display: none; position: absolute; z-index: 1000; top: 62px; left: 50%; transform: translateX(-50%);
    background: var(--vert); color: #fff; padding: 8px 16px; border-radius: 999px; font-size: 14px;
    box-shadow: 0 4px 14px rgba(0,0,0,.3);
  }
  #aide button { margin-left: 10px; background: #fff; color: var(--vert); border: 0; border-radius: 999px; padding: 2px 10px; cursor: pointer; }
  #toast {
    display: none; position: absolute; z-index: 1100; bottom: 24px; left: 50%; transform: translateX(-50%);
    background: #fff; color: var(--vert); padding: 10px 18px; border-radius: 12px; font-weight: 600;
    box-shadow: 0 4px 16px rgba(0,0,0,.3);
  }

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
  .f-chip.user { background: #fbe3cc; color: #8a4a0e; }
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

  /* --- Formulaire d'ajout --- */
  .formobs { padding: 14px; }
  .formobs h2 { margin: 0 0 10px; font-size: 18px; color: var(--vert); }
  .formobs label { display: block; font-size: 12px; font-weight: 700; color: var(--vert); margin: 8px 0 3px; }
  .formobs input, .formobs select, .formobs textarea {
    width: 100%; box-sizing: border-box; padding: 7px 9px; border: 1px solid #cfd8cf;
    border-radius: 9px; font: inherit; font-size: 13px; background: #fff;
  }
  .formobs textarea { resize: vertical; min-height: 54px; }
  .formobs .coord { font-size: 11px; color: #5a6a60; margin-top: 8px; }
  .formobs .actions { display: flex; gap: 8px; margin-top: 12px; }
  .formobs button { flex: 1; padding: 9px; border: 0; border-radius: 10px; font-weight: 700; cursor: pointer; font-size: 14px; }
  .formobs .ok { background: var(--vert); color: #fff; }
  .formobs .non { background: var(--vert-clair); color: var(--vert); }
  .formobs .err { color: #b3402e; font-size: 12px; margin-top: 8px; min-height: 14px; }
</style>
</head>
<body>
<div id="bar">
  <h1>🍃 PokéBio</h1>
  <select id="filtre"><option value="">Tous les groupes</option></select>
  <button id="btnAjout">➕ Ajouter une observation</button>
  <button id="btnPos" class="sec">📍 Ma position</button>
  <span id="compte"></span>
</div>
<div id="aide">Clique sur la carte pour placer ton observation <button id="annuler">Annuler</button></div>
<div id="toast"></div>
<div id="map"></div>

<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<script src="https://unpkg.com/leaflet.markercluster@1.5.3/dist/leaflet.markercluster.js"></script>
<script>
const map = L.map("map").setView([48.99, 2.34], 12);
L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 19,
  attribution: "&copy; OpenStreetMap"
}).addTo(map);

let couche = null;          // observations de référence (GBIF)
let coucheUser = null;      // observations ajoutées par les utilisateurs
let nbRef = 0, nbUser = 0;
let GROUPES = [];
let ESPECES = [];           // {species, nom_francais, groupe}

function esc(s) {
  const d = document.createElement("div");
  d.textContent = s == null ? "" : String(s);
  return d.innerHTML;
}

function majCompte() {
  let t = nbRef + " observations";
  if (nbUser) t += " + " + nbUser + " ajoutée" + (nbUser > 1 ? "s" : "");
  document.getElementById("compte").textContent = t;
}

function toast(msg) {
  const t = document.getElementById("toast");
  t.textContent = msg;
  t.style.display = "block";
  setTimeout(() => { t.style.display = "none"; }, 3500);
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

function rarete(nb) {
  if (nb >= 50) return { cls: "commun", txt: "Commun" };
  if (nb >= 10) return { cls: "peu", txt: "Peu commun" };
  return { cls: "rare", txt: "Rare" };
}

/* ---------- Fiche espèce ---------- */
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
  let obsTxt = obs.join(" — ");
  if (p.utilisateur) obsTxt += "<br>Ajoutée par " + esc(p.pseudo || "un visiteur");
  if (p.commentaire) obsTxt += "<br><i>« " + esc(p.commentaire) + " »</i>";
  if (p.nb) obsTxt += "<br>" + p.nb + " observation" + (p.nb > 1 ? "s" : "") + " dans la base";

  const source = w && w.url
    ? 'Source : <a href="' + esc(w.url) + '" target="_blank" rel="noopener">Wikipédia</a>' + (p.utilisateur ? " / contribution" : " / GBIF")
    : (p.utilisateur ? "Source : contribution d'un utilisateur" : "Source : GBIF");

  return (
    '<div class="f-scroll">' +
      '<div class="f-photo">' + photo +
        '<span class="f-badge ' + r.cls + '">' + r.txt + '</span></div>' +
      '<div class="f-corps">' +
        '<div class="f-carte">' +
          '<h2 class="f-nom">' + esc(p.nom) + '</h2>' +
          '<div class="f-sci">' + esc(p.species || "") + '</div>' +
          '<div class="f-chips">' +
            '<span class="f-chip"><b>Groupe :</b> ' + esc(p.groupe || "—") + '</span>' +
            (p.date ? '<span class="f-chip"><b>Vue le :</b> ' + esc(p.date) + '</span>' : '') +
            (p.utilisateur ? '<span class="f-chip user">Ajout utilisateur</span>' : '') +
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

function lierFiche(layer, p) {
  layer.bindPopup(fiche(p, null, true), { className: "fiche", maxWidth: 310, minWidth: 310 });
  layer.on("popupopen", async () => {
    const w = await wiki(p);
    layer.setPopupContent(fiche(p, w, false));
  });
}

/* ---------- Chargement des couches ---------- */
async function charger(groupe) {
  const url = "/api/observations" + (groupe ? "?groupe=" + encodeURIComponent(groupe) : "");
  const data = await (await fetch(url)).json();
  if (couche) map.removeLayer(couche);
  couche = L.markerClusterGroup();
  L.geoJSON(data, {
    onEachFeature: (f, layer) => {
      lierFiche(layer, f.properties);
      couche.addLayer(layer);
    }
  });
  map.addLayer(couche);
  nbRef = data.features.length;
  majCompte();
  if (data.features.length) map.fitBounds(couche.getBounds().pad(0.1));
}

async function chargerUtilisateurs() {
  const data = await (await fetch("/api/observations-utilisateurs")).json();
  if (coucheUser) map.removeLayer(coucheUser);
  coucheUser = L.geoJSON(data, {
    pointToLayer: (f, latlng) => L.circleMarker(latlng, {
      radius: 9, color: "#fff", weight: 2, fillColor: "#d9731a", fillOpacity: 0.95
    }),
    onEachFeature: (f, layer) => lierFiche(layer, f.properties)
  }).addTo(map);
  nbUser = data.features.length;
  majCompte();
}

/* ---------- Ajout d'une observation ---------- */
let modeAjout = false;
let marqueurTemp = null;

function debutAjout() {
  modeAjout = true;
  map.getContainer().style.cursor = "crosshair";
  document.getElementById("aide").style.display = "block";
}
function finAjout() {
  modeAjout = false;
  map.getContainer().style.cursor = "";
  document.getElementById("aide").style.display = "none";
}

document.getElementById("btnAjout").addEventListener("click", debutAjout);
document.getElementById("annuler").addEventListener("click", finAjout);
document.getElementById("btnPos").addEventListener("click", () => {
  if (!navigator.geolocation) { toast("Géolocalisation non disponible sur cet appareil."); return; }
  navigator.geolocation.getCurrentPosition(
    pos => {
      const ll = L.latLng(pos.coords.latitude, pos.coords.longitude);
      map.setView(ll, 16);
      ouvrirFormulaire(ll);
    },
    () => toast("Position introuvable : autorise la localisation ou clique sur la carte.")
  );
});

map.on("click", e => {
  if (!modeAjout) return;
  finAjout();
  ouvrirFormulaire(e.latlng);
});

function ouvrirFormulaire(latlng) {
  if (marqueurTemp) map.removeLayer(marqueurTemp);
  marqueurTemp = L.circleMarker(latlng, { radius: 9, color: "#fff", weight: 2, fillColor: "#12402b", fillOpacity: 1 }).addTo(map);

  const aujourdhui = new Date().toISOString().slice(0, 10);
  const optionsGroupes = '<option value="">— Je ne sais pas —</option>' +
    GROUPES.map(g => '<option value="' + esc(g) + '">' + esc(g) + '</option>').join("");

  const html =
    '<div class="formobs">' +
      '<h2>➕ Nouvelle observation</h2>' +
      '<label>Espèce observée *</label>' +
      '<input id="f-nom" list="liste-especes" maxlength="120" placeholder="ex : Mésange charbonnière" autocomplete="off">' +
      '<datalist id="liste-especes">' +
        ESPECES.map(s => '<option value="' + esc(s.nom_francais) + '"></option>').join("") +
      '</datalist>' +
      '<label>Nom scientifique (facultatif)</label>' +
      '<input id="f-sci" maxlength="120" placeholder="ex : Parus major">' +
      '<label>Groupe</label>' +
      '<select id="f-groupe">' + optionsGroupes + '</select>' +
      '<label>Date *</label>' +
      '<input id="f-date" type="date" max="' + aujourdhui + '" value="' + aujourdhui + '">' +
      '<label>Commentaire (facultatif)</label>' +
      '<textarea id="f-com" maxlength="500" placeholder="Comportement, nombre d\'individus…"></textarea>' +
      '<label>Pseudo (facultatif)</label>' +
      '<input id="f-pseudo" maxlength="40">' +
      '<div class="coord">📍 ' + latlng.lat.toFixed(5) + ', ' + latlng.lng.toFixed(5) + '</div>' +
      '<div class="err" id="f-err"></div>' +
      '<div class="actions"><button class="non" id="f-non">Annuler</button><button class="ok" id="f-ok">Enregistrer</button></div>' +
    '</div>';

  const popup = L.popup({ className: "fiche", maxWidth: 310, minWidth: 310, closeOnClick: false, autoClose: true })
    .setLatLng(latlng).setContent(html).openOn(map);

  popup.on("remove", () => {
    if (marqueurTemp) { map.removeLayer(marqueurTemp); marqueurTemp = null; }
  });

  const el = popup.getElement();
  const nom = el.querySelector("#f-nom");
  const sci = el.querySelector("#f-sci");
  const grp = el.querySelector("#f-groupe");

  // Si l'espèce est déjà connue, on pré-remplit nom scientifique et groupe
  nom.addEventListener("change", () => {
    const trouve = ESPECES.find(s => s.nom_francais.toLowerCase() === nom.value.trim().toLowerCase());
    if (trouve) {
      sci.value = trouve.species;
      if (trouve.groupe) grp.value = trouve.groupe;
    }
  });

  el.querySelector("#f-non").addEventListener("click", () => map.closePopup(popup));
  el.querySelector("#f-ok").addEventListener("click", async () => {
    const err = el.querySelector("#f-err");
    err.textContent = "";
    const corps = {
      nom_francais: nom.value.trim(),
      species: sci.value.trim() || null,
      groupe: grp.value || null,
      event_date: el.querySelector("#f-date").value,
      latitude: latlng.lat,
      longitude: latlng.lng,
      commentaire: el.querySelector("#f-com").value.trim() || null,
      pseudo: el.querySelector("#f-pseudo").value.trim() || null
    };
    if (corps.nom_francais.length < 2) { err.textContent = "Indique l'espèce observée."; return; }
    if (!corps.event_date) { err.textContent = "Indique la date."; return; }

    try {
      const r = await fetch("/api/observations-utilisateurs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(corps)
      });
      if (!r.ok) {
        const d = await r.json().catch(() => ({}));
        err.textContent = (d.detail && d.detail[0] && d.detail[0].msg) ? d.detail[0].msg : "Erreur lors de l'enregistrement.";
        return;
      }
      map.closePopup(popup);
      toast("✔ Observation ajoutée, merci !");
      await chargerUtilisateurs();
    } catch (e) {
      err.textContent = "Impossible de contacter le serveur.";
    }
  });
}

/* ---------- Démarrage ---------- */
async function init() {
  GROUPES = await (await fetch("/api/groupes")).json();
  const sel = document.getElementById("filtre");
  GROUPES.forEach(g => {
    const o = document.createElement("option");
    o.value = g; o.textContent = g;
    sel.appendChild(o);
  });
  sel.addEventListener("change", () => charger(sel.value));
  fetch("/api/especes").then(r => r.json()).then(d => { ESPECES = d; }).catch(() => {});
  await charger("");
  await chargerUtilisateurs();
}
init();
</script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
def accueil():
    return PAGE
