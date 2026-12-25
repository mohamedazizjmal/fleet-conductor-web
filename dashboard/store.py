"""Chargement des résultats pour le tableau de bord.

Les résultats viennent de `run.py` (dossier results/). Les fiches navires et ports viennent
des CSV, ou de Neo4j si l'on passe --neo4j (même lecture que fc.data.load_neo4j).
"""
import json
import os
import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# palette catégorielle validée pour surface sombre (ordre fixe, une couleur par navire)
SHIP_COLORS = {"S1": "#338ced", "S2": "#e76624", "S3": "#00a888", "S4": "#d28e05",
               "S5": "#e24d8b", "S6": "#0aac23", "S7": "#9887ef", "S8": "#eb6263"}
LABELS = {"calme": "Semaine calme", "mistral": "Coup de mistral", "haute_saison": "Haute saison",
          "meltem": "Meltem fort", "semaine_reelle": "Semaine réelle du 6 oct. 2025 (5 navires)",
          "semaine_reelle_experte": "Semaine réelle, notes d'expert"}


def scenario_label(name):
    if name.startswith("semaine_reelle_reel") or (name.startswith("semaine_reelle") and name not in LABELS):
        return "Semaine réelle : " + name[len("semaine_reelle"):].strip("_")
    if name.startswith("reel_prevision_"):
        d = name[len("reel_prevision_"):]
        try:
            import datetime as _dt
            day = _dt.date.fromisoformat(d)
            if day == _dt.date.today():
                return f"Aujourd'hui · semaine du {day.strftime('%d/%m/%Y')}"
            d = day.strftime("%d/%m/%Y")
        except ValueError:
            pass
        return f"Prévision : semaine du {d}"
    if name.startswith("reel_"):
        return "Météo réelle : " + name[len("reel_"):]
    if name.startswith("fermeture_"):
        _, port, day = name.split("_")
        return f"Fermeture {port} ({day})"
    return LABELS.get(name, name)


class Store:
    def __init__(self, results_dir=None, neo4j=None):
        self.dir = results_dir or os.path.join(ROOT, "results")
        if neo4j:
            from fc.data import load_neo4j
            d = load_neo4j(*neo4j)
            self.ships, self.ports = d.ships, d.ports
        else:
            self.ships = pd.read_csv(os.path.join(ROOT, "data", "ships.csv")).set_index("ship_id", drop=False)
            self.ports = pd.read_csv(os.path.join(ROOT, "data", "ports.csv")).set_index("port_id", drop=False)
        self.ships["k_prop"] = self.ships.prop_motor_power_mw / self.ships.speed_max_kn ** 3
        self.ships["v_eco"] = (self.ships.hotel_load_sea_mw / (2 * self.ships.k_prop)) ** (1 / 3)
        self.scenarios, self.names = {}, []
        self.reload_scenarios()
        self.pareto = {}
        for name in sorted(os.listdir(self.dir)):
            f = os.path.join(self.dir, name, "front.json")
            if name.startswith("pareto_") and os.path.exists(f):
                self.pareto[name[len("pareto_"):]] = json.load(open(f, encoding="utf-8"))
        self.sens = {}
        for name in sorted(os.listdir(self.dir)):
            f = os.path.join(self.dir, name, "sensibilite.json")
            if name.startswith("sensibilite_") and os.path.exists(f):
                self.sens[name[len("sensibilite_"):]] = json.load(open(f, encoding="utf-8"))
        self.nav_imposee = {}
        for name in sorted(os.listdir(self.dir)):
            if name.startswith("navigation_imposee_") and name.endswith(".json"):
                d = json.load(open(os.path.join(self.dir, name), encoding="utf-8"))
                if d.get("trajets"):
                    self.nav_imposee[name[len("navigation_imposee_"):-5]] = d
        self.vss = {}
        for name in sorted(os.listdir(self.dir)):
            if name.startswith("valeur_stochastique_") and name.endswith(".json"):
                self.vss[name[len("valeur_stochastique_"):-5]] = json.load(open(os.path.join(self.dir, name),
                                                                               encoding="utf-8"))
        syn = os.path.join(self.dir, "synthese.json")
        self.synthese = json.load(open(syn, encoding="utf-8")) if os.path.exists(syn) else {}
        self._hs_cache = {}

    def reload_scenarios(self):
        """(Re)lit les scénarios de results/ : appelé au démarrage et quand un scénario du jour apparaît."""
        import datetime as _dt
        sc = dict(self.scenarios)
        present = set()
        for name in sorted(os.listdir(self.dir)):
            p = os.path.join(self.dir, name)
            if os.path.isfile(os.path.join(p, "resultats.json")):
                present.add(name)
                if name not in sc:
                    try:
                        sc[name] = self._load(p)
                    except Exception:  # noqa: BLE001  (fichiers en cours d'écriture)
                        present.discard(name)
        sc = {n: v for n, v in sc.items() if n in present}
        today = "reel_prevision_" + _dt.date.today().isoformat()
        order = ["calme", "mistral", "haute_saison", "meltem"]

        def key(n):
            if n == today:
                return (-1, n)
            if n.startswith("reel_prevision_"):
                return (8, "~" + "".join(chr(255 - ord(c)) for c in n))   # prévisions récentes d'abord
            return (order.index(n) if n in order else 9, n)
        self.scenarios = sc
        self.names = sorted(sc, key=key)
        return self.names

    def today_name(self):
        import datetime as _dt
        n = "reel_prevision_" + _dt.date.today().isoformat()
        return n if n in self.scenarios else None

    @staticmethod
    def _load(p):
        def csv(n):
            # un CSV vide (aucune ressource saturée, par exemple) ne contient qu'un saut de ligne,
            # "\r\n" sous Windows : on renvoie alors un tableau vide au lieu d'une erreur
            f = os.path.join(p, n)
            if not os.path.exists(f):
                return pd.DataFrame()
            try:
                return pd.read_csv(f)
            except pd.errors.EmptyDataError:
                return pd.DataFrame()
        out = dict(res=json.load(open(os.path.join(p, "resultats.json"), encoding="utf-8")),
                   calls=csv("itineraires.csv"), legs=csv("trajets.csv"), cong=csv("prix_congestion.csv"),
                   caps=csv("capacites.csv"), conv=csv("convergence.csv"),
                   geo=json.load(open(os.path.join(p, "geometrie.json"))))
        # type de route de chaque trajet (les anciens fichiers geometrie.json ne l'ont pas : on le lit dans trajets.csv)
        kinds = {}
        L = out["legs"]
        if len(L) and "route" in L:
            for r in L.itertuples():
                kinds[(r.ship, r.de, r.vers, int(r.jour_dep))] = r.route if isinstance(r.route, str) else None
        names = {0: "la plus courte", 1: "évite la houle", 2: "variante"}
        for sh, legs in out["geo"].items():
            for l in legs:
                l.setdefault("jour", int(l["t_dep"] // 24))
                if not isinstance(l.get("kind"), str):
                    l["kind"] = kinds.get((sh, l["de"], l["vers"], l["jour"])) or names.get(l.get("route"), "la plus courte")
        return out

    # --- positions des navires à l'instant t (h) ---
    def positions(self, name, t):
        sc = self.scenarios[name]
        out = []
        for s, legs in sc["geo"].items():
            pos, state = None, None
            for l in legs:
                if l["t_dep"] <= t <= l["t_arr"]:
                    tt = np.array(l["t"])
                    if t <= tt[-1]:
                        pos = (float(np.interp(t, tt, l["lat"])), float(np.interp(t, tt, l["lon"])))
                        state = f"en mer vers {l['vers']} ({l['v']} kn)"
                    else:
                        pos = (l["lat"][-1], l["lon"][-1])
                        state = f"attend au large de {l['vers']}"
                    break
            if pos is None:
                for a, b in zip(legs[:-1], legs[1:]):
                    if a["t_arr"] <= t <= b["t_dep"]:
                        pos, state = (a["lat"][-1], a["lon"][-1]), f"en escale à {a['vers']}"
                        break
            if pos is None:
                first, last = legs[0], legs[-1]
                if t < first["t_dep"]:
                    pos, state = (first["lat"][0], first["lon"][0]), f"à quai à {first['de']}"
                else:
                    pos, state = (last["lat"][-1], last["lon"][-1]), f"arrivé à {last['vers']}"
            out.append(dict(ship=s, lat=pos[0], lon=pos[1], etat=state))
        return pd.DataFrame(out)

    # --- fond de carte hors ligne : masque terre/mer (global-land-mask) ---
    def land_grid(self, res=0.1):
        if ("land", res) not in self._hs_cache:
            from global_land_mask import globe
            lats = np.arange(30 + res / 2, 46.2, res)
            lons = np.arange(-6 + res / 2, 36.5, res)
            LON, LAT = np.meshgrid(lons, lats)
            land = globe.is_land(LAT, LON)
            self._hs_cache[("land", res)] = (lats, lons, np.where(land, 1.0, np.nan))
        return self._hs_cache[("land", res)]

    # --- champ de vagues sur grille 0,25°, NaN sur terre ---
    def waves(self, weather, start=None):
        """Scénario synthétique ou fichier météo réel (même lecteur que run.py)."""
        key = ("waves", weather, start)
        if key not in self._hs_cache:
            from fc.real_weather import load_waves
            if weather.endswith((".nc", ".npz")) and not os.path.isabs(weather) and not os.path.exists(weather):
                weather_path = os.path.join(ROOT, weather)
            else:
                weather_path = weather
            self._hs_cache[key] = load_waves(weather_path, start)
        return self._hs_cache[key]

    def hs_grid(self, weather, t, res=0.25, start=None, scenario=None):
        """Houle sur la grille de la carte. D'abord le fichier houle_carte.npz du scénario (c'est lui qui sert en
        ligne, où les prévisions brutes ne sont pas publiées), sinon calcul depuis la météo ; None si impossible."""
        if scenario:
            from fc.houle_carte import lire
            got = lire(os.path.join(self.dir, scenario), t)
            if got is not None:
                return got
        key = (weather, int(t), res, start)
        if key not in self._hs_cache:
            if weather.endswith((".nc", ".npz")) and not os.path.exists(weather) \
                    and not os.path.exists(os.path.join(ROOT, weather)):
                return None
            from global_land_mask import globe
            lats = np.arange(30 + res / 2, 46.2, res)
            lons = np.arange(-6 + res / 2, 36.5, res)
            LON, LAT = np.meshgrid(lons, lats)
            hs = self.waves(weather, start).hs(LAT, LON, float(t))
            self._hs_cache[key] = (lats, lons, np.where(globe.is_land(LAT, LON), np.nan, hs))
        return self._hs_cache[key]
