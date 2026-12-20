"""Assistant en langage naturel sur le graphe Neo4j.

Une question en français -> une requête Cypher en lecture seule -> le résultat -> une réponse rédigée.

Deux moteurs :
  - « llm »    : un grand modèle de langage traduit la question en Cypher (API compatible OpenAI :
                 Groq gratuit en ligne, ou Ollama en local), puis rédige la réponse ;
  - « règles » : sans clé ni connexion, des modèles de questions fréquentes (navires, ports, escales,
                 règles, scénarios…) reconnus par mots-clés. Toujours disponible : utile en soutenance.
Le moteur LLM retombe sur les règles en cas de panne. Toute requête est vérifiée (aucune écriture
possible) et exécutée dans une transaction en lecture seule.
"""
import json
import os
import re
import unicodedata

import requests

# --------------------------------------------------------------------------------------------
# Schéma du graphe, donné au LLM
# --------------------------------------------------------------------------------------------
SCHEMA = """Graphe Neo4j de Fleet Conductor (planification d'une flotte de 8 paquebots en Méditerranée).

Nœuds et propriétés :
- (:Ship {ship_id ('S1'..'S8'), name, ship_class, build_year, gt, loa_m, beam_m, draft_m, pax_max, crew,
          speed_min_kn, speed_service_kn, speed_max_kn, installed_power_mw, prop_motor_power_mw,
          hotel_load_sea_mw, hotel_load_port_mw, sfoc_g_kwh, scrubber (bool), shore_power (bool),
          hs_comfort_max_m, hs_safety_max_m, cii_rating_ref})
- (:Port {port_id (code à 3 lettres, ex. 'NAP'), name (en français, ex. 'Naples'), city, country (ISO),
          eu_member (bool), lat, lon, cruise_berths, max_loa_m, max_draft_m, max_gt, tender_only (bool),
          tender_capacity_pax_h, shore_power_connectors, lng_bunkering (bool), max_ships_per_day,
          max_megaships_per_day, max_pax_per_day, max_pax_per_ship, is_homeport (bool), attractiveness (1-10),
          min_stay_h, port_fee_eur_per_gt})
- (:Company {company_id, name, group, country})
- (:Fuel {fuel_id ('HFO','MGO','LNG'...), name, sulfur_pct, cf_co2, price_usd_t})
- (:Basin {name: 'Ouest' | 'Centre' | 'Adriatique' | 'Est'})
- (:WeatherZone {zone_id, name, dominant_wind, season, hs_extreme_m, risk_level ('faible','moyen','eleve')})
- (:RegulatoryZone {zone_id, name, zone_type})
- (:Regulation {reg_id, name, authority, category, parameter, value, unit, in_force_since, notes})
- Résultats d'optimisation :
  (:Scenario {id ('calme','mistral','haute_saison','fermeture_NAP_J3', 'reel_...'), F, cost (€), co2 (t),
              fuel_t, ets (€), sick (malades attendus), sat (satisfaction), calls (nb d'escales), cb})
  (:Itinerary {id, ship_id, cost, co2, sick, satisfaction})
  (:Leg {id, scenario, ship_id, order, from_port, to_port, day_dep, hour_dep, day_arr, hour_arr,
         route ('la plus courte' | 'évite la houle' | 'variante' | 'routage météo'), speed_kn, distance_nm, fuel_t, co2_t, ets_eur,
         ets_coverage (1, 0.5 ou 0), sick (malades attendus), hs_max_m (houle maximale rencontrée)})
  (:Capacity {id, port_id, kind ('berth','ships_per_day','pax_per_day','megaships_per_day','shore_power',
              'tender_pax_h'), limit, label, unit})
  (:Slot {scenario, kind ('berth','ships','pax','mega','ops'), port_id, day, hour, congestion_price (€)})

Relations :
- (Company)-[:OPERATES]->(Ship)
- (Ship)-[:HOMEPORT]->(Port)
- (Ship)-[:DEPLOYED_IN]->(Basin)
- (Ship)-[:CAN_BURN {main (bool)}]->(Fuel)
- (Ship)-[:COMPATIBLE_WITH {mode ('quai' | 'mouillage'), shore_power_possible (bool)}]->(Port)
- (Port)-[:IN_BASIN]->(Basin)
- (Port)-[:IN_WEATHER_ZONE]->(WeatherZone)
- (Port)-[:IN_REG_ZONE]->(RegulatoryZone)
- (Port)-[:SUBJECT_TO]->(Regulation), (RegulatoryZone)-[:SUBJECT_TO]->(Regulation)
- (Regulation)-[:APPLIES_TO]->(Ship)
- (Scenario)-[:CONTAINS]->(Itinerary)-[:FOR_SHIP]->(Ship)
- (Itinerary)-[:CALLS_AT {day (0..7), arrival (heure), departure (heure), mode, shore_power (bool)}]->(Port)
- (Slot)-[:AT]->(Port), (Slot)-[:SATURATES]->(Capacity)
- (Itinerary)-[:HAS_LEG {order}]->(Leg)
- (Leg)-[:DEPARTS_FROM]->(Port), (Leg)-[:ARRIVES_AT]->(Port)
- (Leg)-[:CROSSES {distance_nm}]->(WeatherZone), (Leg)-[:CROSSES {distance_nm}]->(RegulatoryZone)
- (Port)-[:HAS_CAPACITY]->(Capacity)

Remarques : la croisière dure 7 jours (jour 0 = départ du port d'attache). Sans précision, le scénario
par défaut est 'calme'. Les noms de ports sont en français (Naples, Venise, Le Pirée (Athènes)…).
"""

RULES = """Règles :
- Réponds UNIQUEMENT par une requête Cypher, sans explication ni balise ```.
- Lecture seule : jamais CREATE, MERGE, SET, DELETE, REMOVE, DROP, LOAD CSV ni CALL de procédure.
- Donne des noms de colonnes clairs en français avec AS (navire, port, jour…).
- Pour trouver un port ou un navire par son nom, utilise toLower(p.name) CONTAINS 'mot' (sans accent si doute)
  ou l'identifiant s'il est donné.
- Ajoute LIMIT 50 sauf si la question demande un total.
- Utilise EXACTEMENT les noms de propriétés du schéma (max_gt, max_loa_m, max_draft_m, max_pax_per_ship…).
- Pour une question « pourquoi un navire ne peut pas aller dans un port », renvoie les caractéristiques du
  navire ET les limites du port (voir l'exemple) : la relation COMPATIBLE_WITH n'existe que si
  tonnage <= max_gt, passagers <= max_pax_per_ship, et (longueur <= max_loa_m et tirant d'eau <= max_draft_m,
  ou mouillage possible avec tenders).
"""

EXAMPLES = [
    ("Quels navires font escale à Naples le jour 3 ?",
     "MATCH (sc:Scenario {id:'calme'})-[:CONTAINS]->(it:Itinerary)-[c:CALLS_AT {day:3}]->(p:Port {port_id:'NAP'})\n"
     "MATCH (it)-[:FOR_SHIP]->(s:Ship)\nRETURN s.name AS navire, c.arrival AS arrivee_h, c.departure AS depart_h"),
    ("Quels ports sont interdits au MSC World Europa ?",
     "MATCH (s:Ship {ship_id:'S1'}), (p:Port) WHERE NOT (s)-[:COMPATIBLE_WITH]->(p)\n"
     "RETURN p.name AS port, p.max_loa_m AS longueur_max_m, p.max_draft_m AS tirant_eau_max_m, p.max_gt AS tonnage_max"),
    ("Pourquoi le Costa Smeralda ne peut pas aller à Venise ?",
     "MATCH (s:Ship {ship_id:'S2'}), (p:Port {port_id:'VCE'})\n"
     "OPTIONAL MATCH (s)-[c:COMPATIBLE_WITH]->(p)\n"
     "RETURN s.name AS navire, p.name AS port, c.mode AS accostage, s.gt AS tonnage_navire, p.max_gt AS tonnage_max_port,\n"
     "       s.pax_max AS passagers, p.max_pax_per_ship AS passagers_max_port, s.loa_m AS longueur_navire_m,\n"
     "       p.max_loa_m AS longueur_max_quai_m, s.draft_m AS tirant_eau_navire_m, p.max_draft_m AS tirant_eau_max_m,\n"
     "       p.tender_capacity_pax_h AS tenders_pax_h"),
    ("Quels navires traversent la mer Égée le jour 2 ?",
     "MATCH (sc:Scenario {id:'calme'})-[:CONTAINS]->(it:Itinerary)-[:HAS_LEG]->(lg:Leg {day_dep:2})-[:CROSSES]->(z:WeatherZone {zone_id:'WZ_AEG'})\n"
     "MATCH (it)-[:FOR_SHIP]->(s:Ship)\nRETURN DISTINCT s.name AS navire, lg.from_port AS depart, lg.to_port AS arrivee, lg.hs_max_m AS houle_max_m"),
    ("Quel scénario émet le plus de CO2 ?",
     "MATCH (sc:Scenario) RETURN sc.id AS scenario, sc.co2 AS co2_t, sc.cost AS cout_eur ORDER BY co2_t DESC LIMIT 50"),
]

FORBIDDEN = re.compile(r"\b(CREATE|MERGE|SET|DELETE|DETACH|REMOVE|DROP|LOAD\s+CSV|FOREACH|CALL)\b", re.I)


def norm(t):
    t = unicodedata.normalize("NFKD", str(t)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def num(x, dec=0):
    """Nombre à la française : 4 211 161 ; 8,5."""
    if x is None:
        return "?"
    txt = f"{float(x):,.{dec}f}".replace(",", "\u202f").replace(".", ",")
    return txt


def a_(nm):
    """« à Naples », « au Pirée », « aux … »."""
    if nm.startswith("Le "):
        return "au " + nm[3:]
    if nm.startswith("Les "):
        return "aux " + nm[4:]
    return "à " + nm


def de_(nm):
    if nm.startswith("Le "):
        return "du " + nm[3:]
    if nm.startswith("Les "):
        return "des " + nm[4:]
    return ("d'" if nm[:1].lower() in "aeiouyéèh" else "de ") + nm


def check_read_only(q):
    q = q.strip().strip("`").strip()
    if q.lower().startswith("cypher"):
        q = q[6:].strip()
    q = q.rstrip(";").strip()
    if ";" in q:
        raise ValueError("une seule requête est autorisée")
    m = FORBIDDEN.search(q)
    if m:
        raise ValueError(f"requête refusée : le mot-clé {m.group(1).upper()} modifierait le graphe")
    if not re.match(r"^\s*(MATCH|OPTIONAL\s+MATCH|WITH|RETURN|UNWIND)\b", q, re.I):
        raise ValueError("la requête doit commencer par MATCH, WITH, RETURN ou UNWIND")
    if not re.search(r"\bLIMIT\s+\d+\s*$", q, re.I) and not re.search(r"\b(count|sum|avg|min|max)\s*\(", q, re.I):
        q += "\nLIMIT 200"
    return q


# --------------------------------------------------------------------------------------------
# Exécution
# --------------------------------------------------------------------------------------------
class Neo4jRunner:
    """Exécute une requête dans une transaction en lecture seule (double sécurité)."""

    def __init__(self, uri, user, password, database=None):
        from neo4j import GraphDatabase
        self.driver = GraphDatabase.driver(uri, auth=(user, password))
        self.driver.verify_connectivity()
        self.database = database

    def __call__(self, q, params=None):
        from neo4j import unit_of_work

        @unit_of_work(timeout=15)
        def work(tx):
            return tx.run(q, params or {}).data()

        with self.driver.session(database=self.database) as s:
            return s.execute_read(work)


# --------------------------------------------------------------------------------------------
# LLM (API compatible OpenAI)
# --------------------------------------------------------------------------------------------
class LLM:
    """Groq (GROQ_API_KEY), ou tout serveur compatible OpenAI (Ollama : LLM_BASE_URL=http://localhost:11434/v1)."""

    def __init__(self, base_url=None, api_key=None, model=None):
        self.base_url = (base_url or os.environ.get("LLM_BASE_URL")
                         or ("https://api.groq.com/openai/v1" if os.environ.get("GROQ_API_KEY") else None))
        self.api_key = api_key or os.environ.get("LLM_API_KEY") or os.environ.get("GROQ_API_KEY") or "ollama"
        default = "openai/gpt-oss-120b" if self.base_url and "groq" in self.base_url else "qwen2.5:7b"
        self.model = model or os.environ.get("LLM_MODEL") or default
        self._checked = False

    @property
    def available(self):
        return bool(self.base_url)

    @property
    def label(self):
        host = "Groq" if "groq" in (self.base_url or "") else "local"
        return f"{self.model} ({host})"

    # modèles préférés, du meilleur au plus léger (les fournisseurs retirent régulièrement des modèles)
    PREFERRED = ["openai/gpt-oss-120b", "qwen/qwen3.6-27b", "openai/gpt-oss-20b", "moonshotai/kimi-k2-instruct"]

    def _pick_model(self):
        """Si le modèle demandé n'existe plus, prend le meilleur modèle disponible chez le fournisseur."""
        r = requests.get(f"{self.base_url.rstrip('/')}/models", headers={"Authorization": f"Bearer {self.api_key}"},
                         timeout=20)
        r.raise_for_status()
        ids = [m["id"] for m in r.json().get("data", [])]
        for m in self.PREFERRED:
            if m in ids:
                return m
        text = [m for m in ids if not any(w in m for w in ("whisper", "tts", "guard", "embed", "orpheus"))]
        if not text:
            raise RuntimeError("aucun modèle de texte disponible chez le fournisseur")
        return text[0]

    def chat(self, messages, temperature=0.0, max_tokens=700):
        for attempt in range(2):
            body = dict(model=self.model, messages=messages, temperature=temperature, max_tokens=max_tokens)
            if "gpt-oss" in self.model:
                body.update(reasoning_effort="low", max_tokens=max_tokens + 1500)
            r = requests.post(f"{self.base_url.rstrip('/')}/chat/completions",
                              headers={"Authorization": f"Bearer {self.api_key}"}, timeout=60, json=body)
            if r.status_code in (400, 404) and "model" in r.text and attempt == 0:
                self.model = self._pick_model()          # modèle retiré : on bascule
                continue
            if r.status_code >= 400:
                try:
                    msg = r.json().get("error", {}).get("message", r.text)
                except ValueError:
                    msg = r.text
                raise RuntimeError(f"HTTP {r.status_code} : {msg[:200]}")
            content = r.json()["choices"][0]["message"].get("content") or ""
            return re.sub(r"<think>.*?</think>", "", content, flags=re.S).strip()
        raise RuntimeError("le fournisseur n'a pas accepté la requête")


# --------------------------------------------------------------------------------------------
# Assistant
# --------------------------------------------------------------------------------------------
class Assistant:
    def __init__(self, run, llm=None):
        self.run = run
        self.llm = llm or LLM()
        self._load_entities()

    def _load_entities(self):
        self.ships = self.run("MATCH (s:Ship) RETURN s.ship_id AS id, s.name AS name ORDER BY id")
        self.ports = self.run("MATCH (p:Port) RETURN p.port_id AS id, p.name AS name, p.city AS city ORDER BY id")
        self.scenarios = [r["id"] for r in self.run("MATCH (sc:Scenario) RETURN sc.id AS id ORDER BY id")]
        self.companies = self.run("MATCH (c:Company) RETURN c.company_id AS id, c.name AS name")
        self.zones = self.run("MATCH (z) WHERE z:WeatherZone OR z:RegulatoryZone "
                              "RETURN z.zone_id AS id, z.name AS name, labels(z)[0] AS label")
        self.zone_alias = {}
        for z in self.zones:
            n = norm(z["name"])
            self.zone_alias[n] = z["id"]
            short = re.sub(r"^(mer|bassin|canal|golfe|sanctuaire|zone|dispositif) (de la |de l |du |des |de |d )?", "", n)
            if len(short) >= 4:
                self.zone_alias[short] = z["id"]
        self.zone_alias.update({"seca": "RZ_MED_SECA", "lion": "WZ_LION", "egee": "WZ_AEG", "ionienne": "WZ_ION",
                                "tyrrhenienne": "WZ_TYR", "ligure": "WZ_LIG", "adriatique": "WZ_ADR", "sicile": "WZ_SIC",
                                "alboran": "WZ_ALB", "marmara": "WZ_MAR", "levantin": "WZ_LEV", "pelagos": "RZ_PELAGOS"})
        self.zone_alias = {k: v for k, v in self.zone_alias.items() if v in {z["id"] for z in self.zones}}
        # alias -> identifiant (nom complet, ville, code, et mots distinctifs du nom)
        self.port_alias, self.ship_alias = {}, {}
        for p in self.ports:
            for a in (p["name"], p["city"], p["id"]):
                if a:
                    self.port_alias[norm(a)] = p["id"]
            base = norm(re.sub(r"\(.*\)", "", p["name"] or ""))
            self.port_alias[base] = p["id"]
            for w in re.findall(r"\((.*?)\)", p["name"] or ""):
                self.port_alias[norm(w)] = p["id"]
        self.port_alias.update({"athenes": "PIR", "piree": "PIR", "rome": "CIV", "tunis": "TUN", "malte": "MLA",
                                "ephese": "KUS", "kusadasi": "KUS", "santorini": "JTR", "nice": "VFR",
                                "majorque": "PMI", "palma": "PMI", "corfu": "CFU"})
        for s in self.ships:
            self.ship_alias[norm(s["name"])] = s["id"]
            self.ship_alias[norm(s["id"])] = s["id"]
            words = norm(s["name"]).split()
            if len(words) > 1:
                self.ship_alias[" ".join(words[1:])] = s["id"]      # « World Europa », « Smeralda »…
            self.ship_alias[words[-1]] = s["id"]                    # « Europa », « Apex », « Laperouse »…

    # ---------------- outils d'extraction ----------------
    @staticmethod
    def _find(alias, q):
        """Identifiants trouvés dans la question, dans l'ordre d'apparition (alias les plus longs d'abord)."""
        found, taken = [], []
        for a in sorted(alias, key=len, reverse=True):
            if len(a) < 3 and not re.fullmatch(r"s\d", a):
                continue
            for m in re.finditer(rf"(?<![a-z0-9]){re.escape(a)}(?![a-z0-9])", q):
                if any(m.start() < e and m.end() > b for b, e in taken):
                    continue
                taken.append((m.start(), m.end()))
                found.append((m.start(), alias[a]))
        out = []
        for _, v in sorted(found):
            if v not in out:
                out.append(v)
        return out

    def _scenario(self, q):
        for key, cands in (("mistral", ["mistral"]), ("haute saison", ["haute_saison"]),
                           ("saison", ["haute_saison"]), ("fermeture", [s for s in self.scenarios if s.startswith("fermeture")]),
                           ("replan", [s for s in self.scenarios if s.startswith("fermeture")]),
                           ("copernicus", [s for s in self.scenarios if "copernicus" in s]),
                           ("open meteo", [s for s in self.scenarios if "openmeteo" in s]),
                           ("reel", [s for s in self.scenarios if s.startswith("reel")]),
                           ("calme", ["calme"])):
            if key in q:
                for c in cands:
                    if c in self.scenarios:
                        return c
        return "calme" if "calme" in self.scenarios else (self.scenarios[0] if self.scenarios else None)

    @staticmethod
    def _day(q):
        m = re.search(r"\b(?:jour|j)\s*(\d)\b", q)
        return int(m.group(1)) if m else None

    # ---------------- moteur à règles ----------------
    def _rules(self, question):
        q = norm(question)
        ports, ships = self._find(self.port_alias, q), self._find(self.ship_alias, q)
        sc, day = self._scenario(q), self._day(q)
        has = lambda *w: any(re.search(rf"\b{x}", q) for x in w)  # noqa: E731
        name = {s["id"]: s["name"] for s in self.ships}
        pname = {p["id"]: p["name"] for p in self.ports}

        # 1. Pourquoi tel navire peut / ne peut pas aller dans tel port
        if ships and ports and has("pourquoi", "peut", "compatible", "acces", "autoris", "interdit", "accoster"):
            s, p = ships[0], ports[0]
            cy = ("MATCH (s:Ship {ship_id:$ship}), (p:Port {port_id:$port})\n"
                  "OPTIONAL MATCH (s)-[c:COMPATIBLE_WITH]->(p)\n"
                  "RETURN s.name AS navire, p.name AS port, c.mode AS accostage, s.gt AS gt, p.max_gt AS gt_max,\n"
                  "       s.pax_max AS pax, p.max_pax_per_ship AS pax_max_port, s.loa_m AS longueur_m,\n"
                  "       p.max_loa_m AS longueur_max_m, s.draft_m AS tirant_eau_m, p.max_draft_m AS tirant_eau_max_m,\n"
                  "       p.tender_capacity_pax_h AS tenders_pax_h")
            rows = self.run(cy, dict(ship=s, port=p))
            r = rows[0]
            if r["accostage"]:
                ans = f"Oui : {r['navire']} peut faire escale {a_(r['port'])}, " + (
                    "à quai." if r["accostage"] == "quai" else "mais au mouillage, avec des tenders (pas de quai adapté).")
            else:
                ans = f"Non : {r['navire']} ne peut pas faire escale {a_(r['port'])}. " + self._reason(r)
            return "compatibilite", cy, dict(ship=s, port=p), rows, ans

        zones = self._find(self.zone_alias, q)
        zname = {z["id"]: z["name"] for z in self.zones}

        # 1b. Trajets qui traversent une zone (météo ou réglementaire)
        if zones and not ports and has("travers", "passe", "trajet", "traversee", "navigu", "croise", "zone", "quels navires"):
            z = zones[0]
            cy = ("MATCH (sc:Scenario {id:$sc})-[:CONTAINS]->(it:Itinerary)-[:HAS_LEG]->(lg:Leg)-[r:CROSSES]->(z {zone_id:$zone})\n"
                  "MATCH (it)-[:FOR_SHIP]->(s:Ship), (lg)-[:DEPARTS_FROM]->(a:Port), (lg)-[:ARRIVES_AT]->(b:Port)\n"
                  "RETURN s.name AS navire, a.name AS depart, b.name AS arrivee, lg.day_dep AS jour,\n"
                  "       r.distance_nm AS milles_dans_la_zone, lg.hs_max_m AS houle_max_m, lg.sick AS malades\n"
                  "ORDER BY jour, navire")
            rows = self.run(cy, dict(sc=sc, zone=z))
            if rows:
                worst = max(rows, key=lambda r: r["houle_max_m"] or 0)
                ans = (f"{len(rows)} trajet(s) traversent la zone « {zname[z]} » (scénario « {sc} »), "
                       f"par {len({r['navire'] for r in rows})} navire(s). Houle la plus forte : {num(worst['houle_max_m'], 1)} m "
                       f"pour {worst['navire']} ({worst['depart']} → {worst['arrivee']}, jour {worst['jour']}).")
            else:
                ans = f"Aucun trajet ne traverse la zone « {zname[z]} » dans le scénario « {sc} »."
            return "zone_traversee", cy, dict(sc=sc, zone=z), rows, ans

        # 1c. Trajets extrêmes (houle, CO2, malades, distance)
        legm = next((m for w, m in (("houle", "hs_max_m"), ("vague", "hs_max_m"), ("malad", "sick"), ("co2", "co2_t"),
                                    ("pollu", "co2_t"), ("long", "distance_nm"), ("carbur", "fuel_t"),
                                    ("rapide", "speed_kn"), ("vite", "speed_kn")) if w in q), None)
        if legm and has("trajet", "traversee", "leg", "navigation") and not ports:
            lab = dict(hs_max_m="houle maximale (m)", sick="malades attendus", co2_t="CO₂ (t)",
                       distance_nm="distance (milles)", fuel_t="carburant (t)", speed_kn="vitesse (nœuds)")[legm]
            cy = ("MATCH (sc:Scenario {id:$sc})-[:CONTAINS]->(it:Itinerary)-[:HAS_LEG]->(lg:Leg)\n"
                  "MATCH (it)-[:FOR_SHIP]->(s:Ship), (lg)-[:DEPARTS_FROM]->(a:Port), (lg)-[:ARRIVES_AT]->(b:Port)\n"
                  "OPTIONAL MATCH (lg)-[:CROSSES]->(w:WeatherZone)\n"
                  f"RETURN s.name AS navire, a.name AS depart, b.name AS arrivee, lg.day_dep AS jour, lg.{legm} AS valeur,\n"
                  "       lg.route AS route, collect(w.name) AS zones_meteo\n"
                  "ORDER BY valeur DESC LIMIT 10")
            rows = self.run(cy, dict(sc=sc))
            if rows:
                r = rows[0]
                ans = (f"Trajet avec la plus forte valeur de {lab} (scénario « {sc} ») : {r['navire']}, "
                       f"{r['depart']} → {r['arrivee']} le jour {r['jour']} ({num(r['valeur'], 1)}), route « {r['route']} »"
                       + (f", à travers {', '.join(r['zones_meteo'])}." if r["zones_meteo"] else "."))
            else:
                ans = "Pas de trajets dans le graphe : relancez run.py puis tools/neo4j_tools.py writeback."
            return "trajets_extremes", cy, dict(sc=sc), rows, ans

        # 1d. Capacités (contraintes) d'un port
        if ports and has("capacite", "contrainte", "limite", "quota", "combien de navires", "combien de passagers"):
            p = ports[0]
            cy = ("MATCH (p:Port {port_id:$port})-[:HAS_CAPACITY]->(k:Capacity)\n"
                  "OPTIONAL MATCH (sl:Slot)-[:SATURATES]->(k)\n"
                  "RETURN k.label AS contrainte, k.limit AS limite, k.unit AS unite,\n"
                  "       count(sl) AS saturations, max(sl.congestion_price) AS prix_max_eur\n"
                  "ORDER BY contrainte")
            rows = self.run(cy, dict(port=p))
            ans = (f"Contraintes de capacité {de_(pname[p])} : "
                   + "; ".join(f"{r['contrainte']} : {num(r['limite'])} {r['unite']}"
                               + (f" (saturée {r['saturations']} fois, jusqu'à {num(r['prix_max_eur'])} €)"
                                  if r["saturations"] else "") for r in rows) + ".") if rows else \
                f"Aucune contrainte de capacité enregistrée pour {pname[p]} (relancez tools/neo4j_tools.py load)."
            return "capacites_port", cy, dict(port=p), rows, ans

        # 2. Escales dans un port (qui passe par…, impact d'une fermeture)
        if ports and (has("escale", "passe", "touche", "ferme", "fermeture", "qui", "quels navires", "navires", "arrive")
                      and not has("regle", "reglement", "norme", "loi")):
            p = ports[0]
            cy = ("MATCH (sc:Scenario {id:$sc})-[:CONTAINS]->(it:Itinerary)-[c:CALLS_AT]->(p:Port {port_id:$port})\n"
                  "WHERE $day IS NULL OR c.day = $day\n"
                  "MATCH (it)-[:FOR_SHIP]->(s:Ship)\n"
                  "RETURN s.name AS navire, c.day AS jour, c.arrival AS arrivee_h, c.departure AS depart_h,\n"
                  "       c.mode AS accostage\nORDER BY jour, navire")
            rows = self.run(cy, dict(sc=sc, port=p, day=day))
            when = f" le jour {day}" if day is not None else " pendant la semaine"
            if not rows:
                ans = f"Aucun navire ne fait escale {a_(pname[p])}{when} (scénario « {sc} »)."
            else:
                lst = ", ".join(f"{r['navire']} (jour {r['jour']}, {r['arrivee_h']} h – {r['depart_h']} h)" for r in rows)
                verb = "seraient touchés par une fermeture" if has("ferme", "fermeture", "touche") else "font escale"
                ans = f"{len(rows)} navire(s) {verb} {a_(pname[p])}{when} (scénario « {sc} ») : {lst}."
            home = [r["navire"] for r in self.run(
                "MATCH (s:Ship)-[:HOMEPORT]->(p:Port {port_id:$port}) RETURN s.name AS navire ORDER BY navire", dict(port=p))]
            if home and day in (None, 0, 7):
                ans += (f" C'est aussi le port d'attache de {', '.join(home)} (départ le jour 0, retour le jour 7)"
                        + (", également concernés par une fermeture." if has("ferme", "fermeture", "touche") else "."))
            return "escales_port", cy, dict(sc=sc, port=p, day=day), rows, ans

        # 3. Règles applicables à un port
        if ports and has("regle", "reglement", "norme", "loi", "contrainte", "restriction", "ets", "seca", "fueleu"):
            p = ports[0]
            cy = ("MATCH (p:Port {port_id:$port})-[:SUBJECT_TO]->(g:Regulation)\n"
                  "RETURN g.name AS regle, g.authority AS autorite, g.parameter AS parametre, g.value AS valeur,\n"
                  "       g.unit AS unite, 'port' AS via\n"
                  "UNION\n"
                  "MATCH (p:Port {port_id:$port})-[:IN_REG_ZONE]->(z:RegulatoryZone)-[:SUBJECT_TO]->(g:Regulation)\n"
                  "RETURN g.name AS regle, g.authority AS autorite, g.parameter AS parametre, g.value AS valeur,\n"
                  "       g.unit AS unite, 'zone ' + z.name AS via")
            rows = self.run(cy, dict(port=p))
            ans = (f"{len(rows)} règle(s) s'appliquent à une escale {a_(pname[p])} : "
                   + "; ".join(f"{r['regle']} ({r['parametre']} = {r['valeur']} {r['unite'] or ''})".replace(" )", ")")
                               for r in rows) + ".") if rows else f"Aucune règle particulière n'est liée {a_(pname[p])}."
            return "regles_port", cy, dict(port=p), rows, ans

        # 4. Ports interdits à un navire
        if ships and has("interdit", "exclu", "impossible", "ne peut pas", "pas acces", "inaccessible"):
            s = ships[0]
            cy = ("MATCH (s:Ship {ship_id:$ship}), (p:Port) WHERE NOT (s)-[:COMPATIBLE_WITH]->(p)\n"
                  "RETURN s.name AS navire, p.name AS port, NULL AS accostage, s.gt AS gt, p.max_gt AS gt_max,\n"
                  "       s.pax_max AS pax, p.max_pax_per_ship AS pax_max_port, s.loa_m AS longueur_m,\n"
                  "       p.max_loa_m AS longueur_max_m, s.draft_m AS tirant_eau_m, p.max_draft_m AS tirant_eau_max_m,\n"
                  "       p.tender_capacity_pax_h AS tenders_pax_h\nORDER BY port")
            rows = self.run(cy, dict(ship=s))
            for r in rows:
                r["raison"] = self._reason(r, short=True)
            rows = [dict(port=r["port"], raison=r["raison"]) for r in rows]
            ans = (f"{name[s]} ne peut pas aller dans {len(rows)} port(s) : "
                   + "; ".join(f"{r['port']} ({r['raison']})" for r in rows) + ".") if rows else \
                f"{name[s]} peut aller dans tous les ports du graphe."
            return "ports_interdits", cy, dict(ship=s), rows, ans

        # 5. Itinéraire d'un navire
        if ships and has("itineraire", "escales", "parcours", "route", "programme", "planning", "plan", "ou va", "passe"):
            s = ships[0]
            cy = ("MATCH (sc:Scenario {id:$sc})-[:CONTAINS]->(it:Itinerary)-[:FOR_SHIP]->(s:Ship {ship_id:$ship})\n"
                  "MATCH (it)-[c:CALLS_AT]->(p:Port)\n"
                  "RETURN c.day AS jour, p.name AS port, c.arrival AS arrivee_h, c.departure AS depart_h,\n"
                  "       c.mode AS accostage, c.shore_power AS branche_a_quai, it.cost AS cout_eur, it.co2 AS co2_t\n"
                  "ORDER BY jour")
            rows = self.run(cy, dict(sc=sc, ship=s))
            if rows:
                h = self.run("MATCH (s:Ship {ship_id:$ship})-[:HOMEPORT]->(p:Port) RETURN p.name AS port", dict(ship=s))
                hp = h[0]["port"] if h else "?"
                ans = (f"Itinéraire {de_(name[s])} (scénario « {sc} ») : départ {de_(hp)} le jour 0, puis "
                       + " → ".join(f"J{r['jour']} {r['port']}" for r in rows)
                       + f". Coût {num(rows[0]['cout_eur'])} €, {num(rows[0]['co2_t'])} t de CO₂.")
                rows = [{k: v for k, v in r.items() if k not in ("cout_eur", "co2_t")} for r in rows]
            else:
                ans = f"Pas d'itinéraire {de_(name[s])} pour le scénario « {sc} » (lancez tools/neo4j_tools.py writeback)."
            return "itineraire", cy, dict(sc=sc, ship=s), rows, ans

        # 6. Ports accessibles à un navire
        if ships and has("accessible", "compatible", "peut aller", "ports possibles", "ou peut", "peut faire escale"):
            s = ships[0]
            cy = ("MATCH (s:Ship {ship_id:$ship})-[c:COMPATIBLE_WITH]->(p:Port)\n"
                  "RETURN p.name AS port, p.country AS pays, c.mode AS accostage,\n"
                  "       c.shore_power_possible AS prise_a_quai\nORDER BY accostage DESC, port")
            rows = self.run(cy, dict(ship=s))
            quai = sum(r["accostage"] == "quai" for r in rows)
            ans = f"{name[s]} peut faire escale dans {len(rows)} ports : {quai} à quai et {len(rows) - quai} au mouillage."
            return "ports_compatibles", cy, dict(ship=s), rows, ans

        # 7. Fiche d'un navire
        if ships:
            s = ships[0]
            cy = ("MATCH (s:Ship {ship_id:$ship})\n"
                  "OPTIONAL MATCH (c:Company)-[:OPERATES]->(s)\n"
                  "OPTIONAL MATCH (s)-[:HOMEPORT]->(h:Port)\n"
                  "OPTIONAL MATCH (s)-[b:CAN_BURN]->(f:Fuel) WHERE b.main = true\n"
                  "RETURN s.name AS navire, c.name AS compagnie, s.build_year AS annee, s.gt AS gt, s.loa_m AS longueur_m,\n"
                  "       s.draft_m AS tirant_eau_m, s.pax_max AS passagers, s.crew AS equipage,\n"
                  "       s.speed_service_kn AS vitesse_service_kn, f.name AS carburant, s.scrubber AS epurateur,\n"
                  "       s.shore_power AS branchement_quai, h.name AS port_attache")
            rows = self.run(cy, dict(ship=s))
            r = rows[0]
            ans = (f"{r['navire']} ({r['compagnie']}, mis en service en {r['annee']}) : {num(r['gt'])} GT, "
                   f"{num(r['longueur_m'])} m, {num(r['passagers'])} passagers, {num(r['equipage'])} membres d'équipage, "
                   f"carburant principal {r['carburant']}, port d'attache {r['port_attache']}.")
            return "fiche_navire", cy, dict(ship=s), rows, ans

        # 8. Fiche d'un port
        if ports:
            p = ports[0]
            cy = ("MATCH (p:Port {port_id:$port})\n"
                  "OPTIONAL MATCH (p)-[:IN_BASIN]->(b:Basin)\n"
                  "OPTIONAL MATCH (p)-[:IN_WEATHER_ZONE]->(w:WeatherZone)\n"
                  "OPTIONAL MATCH (s:Ship)-[:COMPATIBLE_WITH]->(p)\n"
                  "RETURN p.name AS port, p.country AS pays, b.name AS bassin, w.name AS zone_meteo,\n"
                  "       p.cruise_berths AS postes, p.max_loa_m AS longueur_max_m, p.max_draft_m AS tirant_eau_max_m,\n"
                  "       p.max_ships_per_day AS navires_max_jour, p.shore_power_connectors AS prises_quai,\n"
                  "       p.attractiveness AS attractivite, count(DISTINCT s) AS navires_compatibles")
            rows = self.run(cy, dict(port=p))
            r = rows[0]
            ans = (f"{r['port']} ({r['pays']}, bassin {r['bassin']}) : {r['postes']} poste(s) à quai pour paquebots, "
                   f"attractivité {r['attractivite']}/10, {r['navires_compatibles']} navire(s) sur 8 peuvent y faire escale.")
            return "fiche_port", cy, dict(port=p), rows, ans

        # 9. Congestion
        if has("congestion", "sature", "encombre", "goulot", "prix dual", "capacite"):
            cy = ("MATCH (sl:Slot {scenario:$sc})-[:AT]->(p:Port) WHERE sl.congestion_price > 0\n"
                  "RETURN p.name AS port, sl.kind AS ressource, sl.day AS jour, sl.hour AS heure,\n"
                  "       sl.congestion_price AS prix_eur\nORDER BY prix_eur DESC LIMIT 10")
            rows = self.run(cy, dict(sc=sc))
            ans = (f"Ressources les plus disputées (scénario « {sc} ») : "
                   + "; ".join(f"{r['port']} jour {r['jour']} ({num(r['prix_eur'])} €)" for r in rows[:5]) + "."
                   ) if rows else f"Aucune ressource saturée dans le scénario « {sc} »."
            return "congestion", cy, dict(sc=sc), rows, ans

        # 10. Classement des navires d'un scénario
        metric = next((m for w, m in (("co2", "co2"), ("pollu", "co2"), ("emet", "co2"), ("malad", "sick"),
                                      ("inconfort", "sick"), ("cher", "cost"), ("cout", "cost"),
                                      ("satisf", "satisfaction")) if w in q), None)
        if metric and has("navire", "bateau", "paquebot", "lequel", "quel"):
            lab = dict(co2="CO₂ émis (t)", sick="malades attendus", cost="coût (€)", satisfaction="satisfaction")[metric]
            cy = ("MATCH (sc:Scenario {id:$sc})-[:CONTAINS]->(it:Itinerary)-[:FOR_SHIP]->(s:Ship)\n"
                  f"RETURN s.name AS navire, it.{metric} AS valeur, it.cost AS cout_eur, it.co2 AS co2_t, it.sick AS malades\n"
                  "ORDER BY valeur DESC")
            rows = self.run(cy, dict(sc=sc))
            ans = (f"Classement par {lab} (scénario « {sc} ») : en tête {rows[0]['navire']} "
                   f"({num(rows[0]['valeur'], 1)}), en dernier {rows[-1]['navire']} ({num(rows[-1]['valeur'], 1)})."
                   ) if rows else "Aucun résultat : lancez tools/neo4j_tools.py writeback."
            return "classement", cy, dict(sc=sc), rows, ans

        # 11. Scénarios
        if has("scenario", "comparer", "compare", "meilleur plan", "resultat", "bilan", "total"):
            cy = ("MATCH (sc:Scenario)\n"
                  "RETURN sc.id AS scenario, sc.cost AS cout_eur, sc.co2 AS co2_t, sc.sick AS malades,\n"
                  "       sc.calls AS escales\nORDER BY cout_eur")
            rows = self.run(cy)
            ans = ("Résultats des scénarios : " + "; ".join(
                f"{r['scenario']} : {num(r['cout_eur'])} €, {num(r['co2_t'])} t de CO₂, {num(r['malades'])} malades"
                for r in rows) + ".") if rows else "Aucun scénario dans le graphe."
            return "scenarios", cy, {}, rows, ans

        # 12. Ports avec un équipement
        feat = next((f for w, f in (("electri", "shore"), ("branch", "shore"), ("prise", "shore"), ("gnl", "lng"),
                                    ("lng", "lng"), ("souter", "lng"), ("tender", "tender"), ("mouillage", "tender"),
                                    ("attract", "attr"), ("beau", "attr")) if w in q), None)
        if feat:
            cy = {"shore": "MATCH (p:Port) WHERE p.shore_power_connectors > 0\n"
                           "RETURN p.name AS port, p.shore_power_connectors AS prises_quai ORDER BY prises_quai DESC",
                  "lng": "MATCH (p:Port) WHERE p.lng_bunkering = true RETURN p.name AS port, p.country AS pays ORDER BY port",
                  "tender": "MATCH (p:Port) WHERE p.tender_only = true OR p.tender_capacity_pax_h > 0\n"
                            "RETURN p.name AS port, p.tender_only AS mouillage_seul, p.tender_capacity_pax_h AS tenders_pax_h\n"
                            "ORDER BY port",
                  "attr": "MATCH (p:Port) RETURN p.name AS port, p.attractiveness AS attractivite\n"
                          "ORDER BY attractivite DESC LIMIT 10"}[feat]
            rows = self.run(cy)
            title = dict(shore="Ports équipés de prises électriques à quai", lng="Ports proposant le GNL",
                         tender="Ports avec mouillage et tenders", attr="Ports les plus attractifs")[feat]
            ans = f"{title} : " + ", ".join(r["port"] for r in rows) + "."
            return "equipements", cy, {}, rows, ans

        # 13. Zones météo à risque
        if has("meteo", "vent", "houle", "tempete", "risque", "zone"):
            cy = ("MATCH (p:Port)-[:IN_WEATHER_ZONE]->(w:WeatherZone)\n"
                  "RETURN w.name AS zone, w.dominant_wind AS vent_dominant, w.risk_level AS risque,\n"
                  "       w.hs_extreme_m AS houle_extreme_m, collect(p.name) AS ports\n"
                  "ORDER BY houle_extreme_m DESC")
            rows = self.run(cy)
            hi = [r["zone"] for r in rows if r["risque"] == "eleve"]
            ans = f"Zones météo à risque élevé : {', '.join(hi)}." if hi else "Aucune zone à risque élevé."
            return "meteo", cy, {}, rows, ans

        # 14. Compagnies
        if has("compagnie", "armateur", "groupe", "msc", "costa", "celebrity", "viking", "silversea", "ponant"):
            cy = ("MATCH (c:Company)-[:OPERATES]->(s:Ship)\n"
                  "RETURN c.name AS compagnie, c.group AS groupe, collect(s.name) AS navires ORDER BY compagnie")
            rows = self.run(cy)
            ans = "Compagnies : " + "; ".join(f"{r['compagnie']} ({', '.join(r['navires'])})" for r in rows) + "."
            return "compagnies", cy, {}, rows, ans
        return None

    @staticmethod
    def _reason(r, short=False):
        why = []
        if r.get("gt_max") is not None and r["gt"] > r["gt_max"]:
            why.append(f"tonnage de {num(r['gt'])} GT au-dessus de la limite de {num(r['gt_max'])} GT")
        if r.get("pax_max_port") is not None and r["pax"] > r["pax_max_port"]:
            why.append(f"{num(r['pax'])} passagers pour une limite de {num(r['pax_max_port'])} par navire")
        if r.get("longueur_max_m") is not None and r["longueur_m"] > r["longueur_max_m"]:
            why.append(f"longueur de {num(r['longueur_m'])} m pour un quai de {num(r['longueur_max_m'])} m maximum")
        if r.get("tirant_eau_max_m") is not None and r["tirant_eau_m"] > r["tirant_eau_max_m"]:
            why.append(f"tirant d'eau de {num(r['tirant_eau_m'], 1)} m pour {num(r['tirant_eau_max_m'], 1)} m maximum")
        if why and not r.get("tenders_pax_h") and not any("tonnage" in w or "passagers" in w for w in why):
            why.append("sans mouillage possible avec tenders")
        if not why:
            why.append("pas de quai adapté ni de mouillage")
        txt = ", ".join(why)
        return txt if short else txt[0].upper() + txt[1:] + "."

    # ---------------- moteur LLM ----------------
    def _llm(self, question):
        msgs = [{"role": "system", "content": SCHEMA + "\n" + RULES}]
        for qq, cc in EXAMPLES:
            msgs += [{"role": "user", "content": qq}, {"role": "assistant", "content": cc}]
        msgs.append({"role": "user", "content": question})
        cy, rows, err = None, None, None
        for _ in range(2):                       # une seconde chance si la requête échoue
            raw = self.llm.chat(msgs)
            raw = re.sub(r"^```(?:cypher)?|```$", "", raw.strip(), flags=re.M).strip()
            try:
                cy = check_read_only(raw)
                rows = self.run(cy)
                err = None
                break
            except Exception as e:               # noqa: BLE001
                err = str(e)
                msgs += [{"role": "assistant", "content": raw},
                         {"role": "user", "content": f"Erreur : {err[:400]}. Corrige la requête."}]
        if err:
            raise RuntimeError(err)
        data = json.dumps(rows[:40], ensure_ascii=False, default=str)
        ans = self.llm.chat([
            {"role": "system", "content": "Tu es l'assistant du centre de contrôle Fleet Conductor, qui planifie une flotte "
                                          "de paquebots. Réponds en français, en 1 à 3 phrases, pour un responsable "
                                          "d'exploitation : cite les chiffres utiles (avec unités) et explique la cause. "
                                          "N'emploie jamais les noms techniques du graphe (COMPATIBLE_WITH, Itinerary, "
                                          "max_gt…). N'utilise que les données fournies ; si elles sont vides, dis-le."},
            {"role": "user", "content": f"Question : {question}\nRequête : {cy}\nDonnées ({len(rows)} lignes) : {data}"}],
            temperature=0.2, max_tokens=300)
        return cy, rows, ans

    # ---------------- point d'entrée ----------------
    def ask(self, question, engine="auto"):
        """Retourne dict(answer, cypher, params, rows, engine, note)."""
        question = (question or "").strip()
        if not question:
            return dict(answer="Posez une question.", cypher="", params={}, rows=[], engine="", note="")
        note = ""
        if engine == "auto":                     # les règles, exactes, d'abord ; le LLM pour tout le reste
            try:
                res = self._rules(question)
            except Exception:                    # noqa: BLE001
                res = None
            if res is not None:
                intent, cy, params, rows, ans = res
                return dict(answer=ans, cypher=cy, params=params, rows=rows, engine=f"règles · {intent}", note="")
        if engine in ("auto", "llm") and self.llm.available:
            try:
                cy, rows, ans = self._llm(question)
                return dict(answer=ans, cypher=cy, params={}, rows=rows, engine=f"LLM · {self.llm.label}", note="")
            except Exception as e:               # noqa: BLE001
                note = f"Le LLM n'a pas pu répondre ({str(e)[:120]}) : réponse par les règles."
        elif engine == "llm":
            note = "Aucun LLM configuré (GROQ_API_KEY ou LLM_BASE_URL) : réponse par les règles."
        try:
            res = self._rules(question)
        except Exception as e:                   # noqa: BLE001
            return dict(answer=f"Erreur pendant la requête : {e}", cypher="", params={}, rows=[],
                        engine="règles", note=note)
        if res is None:
            return dict(answer="Je n'ai pas reconnu la question. Essayez par exemple : « Quels navires font escale "
                               "à Naples le jour 3 ? », « Pourquoi le MSC World Europa ne peut pas aller à Venise ? », "
                               "« Itinéraire du Celebrity Apex sous mistral », « Quels ports ont des prises "
                               "électriques ? ». Avec un LLM configuré, toutes les questions sont possibles.",
                        cypher="", params={}, rows=[], engine="règles", note=note)
        intent, cy, params, rows, ans = res
        return dict(answer=ans, cypher=cy, params=params, rows=rows, engine=f"règles · {intent}", note=note)


EXAMPLE_QUESTIONS = [
    "Quels navires seraient touchés si Naples ferme le jour 3 ?",
    "Pourquoi le MSC World Europa ne peut pas aller à Venise ?",
    "Itinéraire du Celebrity Apex sous mistral",
    "Quels ports sont interdits au Costa Smeralda ?",
    "Quel navire émet le plus de CO2 ?",
    "Quelles règles s'appliquent à La Goulette ?",
    "Quels ports ont des prises électriques à quai ?",
    "Compare les scénarios",
    "Quels trajets traversent le golfe du Lion sous mistral ?",
    "Quel trajet a la plus forte houle sous mistral ?",
    "Quelles sont les capacités du port de Mykonos ?",
]
