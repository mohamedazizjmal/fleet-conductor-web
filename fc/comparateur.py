"""Comparateur de trajet : toutes les façons d'aller d'un port à un autre, et le meilleur compromis.

Pour un navire, un port de départ, un port d'arrivée, un jour et une météo, on énumère :
  - chaque route candidate (la plus courte, évite la houle, variante, routage météo recalculé
    pour l'heure de départ) ;
  - chaque horaire (départ 17 h / 19 h, arrivée 7 h / 9 h, 1 ou 2 nuits de mer) -> la durée ;
  - chaque profil de vitesse (constante, ou optimisé tronçon par tronçon, fc/legs.py).
Chaque variante est notée sur 4 critères :
  consommation (carburant, CO2, coût carburant + EU ETS), durée (h de mer),
  sécurité (houle max rencontrée ; au-delà du seuil du navire la variante est INTERDITE),
  confort (passagers malades, ISO 2631-1).
Parmi les variantes sûres, on marque celles qui sont non dominées (front de Pareto du trajet)
et on recommande celle qui minimise un score pondéré par le décideur, chaque critère étant
ramené entre 0 (meilleure variante) et 1 (pire variante).

    python -m fc.comparateur S1 BCN MRS --jour 0 --meteo mistral
"""
import argparse
import glob
import os
import pickle

import numpy as np
import pandas as pd

from fc.config import Config
from fc.data import load_csv
from fc.physics import ShipModel
from fc.legs import speed_profile, _times

PROFILS = (("constante", None), ("optimisée", 1.0), ("lissée", 0.5))
CRITERES = {"conso": ("cout", "Consommation"), "duree": ("duree_h", "Durée"), "confort": ("malades", "Confort")}


def meteos_disponibles(results_dir="results"):
    """Météos dont les routes sont déjà calculées (cache v2 de run.py) : {étiquette: (nom, début)}."""
    out = {}
    files = glob.glob(os.path.join(results_dir, "cache_*_v2.pkl")) + glob.glob(os.path.join(results_dir, "cache_*_v2.pkl.gz"))
    for f in sorted(files):
        tag = os.path.basename(f)[len("cache_"):].split("_v2.pkl")[0]
        if tag.endswith("_etendu"):
            continue
        if tag in ("calme", "mistral", "meltem"):
            out[tag] = (tag, None)
            continue
        parts = tag.rsplit("_", 1)        # fichier réel : <nom>_<AAAA-MM-JJ>
        if len(parts) == 2 and len(parts[1]) == 10:
            hits = glob.glob(os.path.join("data", "meteo", parts[0] + ".*"))
            if hits:
                hits = [h for h in hits if ".partial." not in h] or hits
                lab = f"prévision du {parts[1]}" if parts[0].startswith("prevision_") else f"{parts[0]} (réel)"
                out[lab] = (hits[0], parts[1])
    return out


class Comparateur:
    def __init__(self, results_dir="results"):
        self.dir = results_dir
        self.cfg = Config()
        self.data = load_csv(self.cfg.data_dir)
        self.ships = {s: ShipModel(self.data.ships.loc[s], self.data.fuels, self.cfg) for s in self.cfg.ship_ids}
        self._routes, self._waves = {}, {}

    def _load(self, meteo):
        if meteo not in self._routes:
            import run
            name, start = meteos_disponibles(self.dir).get(meteo, (meteo, None))
            tag = os.path.splitext(os.path.basename(name))[0]
            path = os.path.join(self.dir, f"cache_{tag}{'_' + start if start else ''}{self.cfg.tag_navigation()}.pkl")
            if os.path.exists(path):
                routes, _ = pickle.load(open(path, "rb"))
            else:                                            # cache compressé (déploiement en ligne)
                import gzip
                with gzip.open(path + ".gz", "rb") as f:
                    routes, _ = pickle.load(f)
            self._routes[meteo] = routes
            self._waves[meteo] = run.load_waves(name, start)
        return self._routes[meteo], self._waves[meteo]

    def ports_possibles(self, ship):
        m = self.ships[ship]
        return sorted({p for (s, p) in self.data.compat if s == ship} | {m.home, m.end})

    def variantes(self, ship, i, j, jour, meteo):
        routes, waves = self._load(meteo)
        if (i, j) not in routes:
            return pd.DataFrame(), {}
        cfg, m = self.cfg, self.ships[ship]
        eu = self.data.ports["eu_member"].to_dict()
        phi = 0.5 * (eu[i] + eu[j])
        rlist = routes[(i, j)]
        L0 = rlist[0]["length_nm"]
        rows, traces = [], {}
        for h0 in cfg.dep_hours:
            t0 = 24 * jour + h0
            for r, R in enumerate(rlist):
                if R.get("deps") is not None and t0 not in R["deps"]:
                    continue
                traces[r] = R
                for n in range(1, cfg.max_nights_per_leg + 1):
                    if jour + n > cfg.horizon_days or (n >= 2 and L0 < 200):
                        continue
                    for h1 in cfg.arr_hours:
                        dt = 24 * n + h1 - h0
                        v_need = R["length_nm"] / dt
                        if v_need > m.vmax:
                            continue
                        v0 = max(v_need, m.vmin)
                        tm = _times(t0, R["dist"], v0)
                        hs = waves.hs(R["lat"], R["lon"], tm)
                        cos = np.cos(np.radians(waves.direction(R["lat"], R["lon"], tm) - R["heading"]))
                        a = m.k * (1 + m.beta * hs ** 2 * (1 + cos) / 2)
                        seen = []
                        for nom, theta in PROFILS:
                            v = np.full(len(R["dist"]), v0) if theta is None else \
                                speed_profile(a, R["dist"], dt, m.vmin, m.vmax, theta)
                            if v is None or any(np.allclose(v, w) for w in seen):
                                continue
                            seen.append(v)
                            tv = _times(t0, R["dist"], v)
                            hsv = waves.hs(R["lat"], R["lon"], tv)
                            wd = waves.direction(R["lat"], R["lon"], tv)
                            sail = float((R["dist"] / v).sum())
                            res = m.leg(R["dist"], R["heading"], hsv, wd, v, max(0.0, dt - sail), phi)
                            rows.append(dict(
                                route_id=r, route=R.get("kind", "la plus courte"), distance_nm=round(R["length_nm"]),
                                depart=f"J{jour} {h0} h", arrivee=f"J{jour + n} {h1} h", nuits=n,
                                duree_h=round(sail, 1), escale_perdue_h=round(max(0.0, dt - sail), 1),
                                vitesse=nom, v_moy=round(R["length_nm"] / sail, 1),
                                v_min=round(float(v.min()), 1), v_max=round(float(v.max()), 1),
                                carburant_t=round(res["fuel_t"], 2), co2_t=round(res["co2"], 1),
                                cout=round(res["cost"]), malades=round(res["sick"], 1),
                                hs_max=round(float(res["max_hs"]), 2), seuil=m.hs_safety,
                                sure=bool(res["max_hs"] <= m.hs_safety),
                                J_modele=round(res["cost"] + cfg.w_sick * res["sick"])))
        df = pd.DataFrame(rows)
        if len(df):
            df = df.drop_duplicates(subset=["route_id", "depart", "arrivee", "v_min", "v_max"]).reset_index(drop=True)
        return df, traces

    @staticmethod
    def evaluer(df, poids):
        """Pareto (variantes sûres) + score pondéré. poids = {"conso": w, "duree": w, "confort": w}."""
        df = df.copy()
        df["pareto"] = False
        df["score"] = np.nan
        ok = df.index[df.sure]
        if not len(ok):
            return df, None
        X = df.loc[ok, [c for c, _ in CRITERES.values()]].to_numpy(float)
        for a, ia in enumerate(ok):
            dom = np.all(X <= X[a], axis=1) & np.any(X < X[a], axis=1)
            df.loc[ia, "pareto"] = not dom.any()
        lo, hi = X.min(axis=0), X.max(axis=0)
        N = (X - lo) / np.where(hi > lo, hi - lo, 1.0)
        w = np.array([max(poids.get(k, 0.0), 0.0) for k in CRITERES])
        w = w / w.sum() if w.sum() > 0 else np.full(3, 1 / 3)
        df.loc[ok, "score"] = (N * w).sum(axis=1).round(3)
        best = int(df.loc[ok, "score"].idxmin())
        return df, best


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ship"); ap.add_argument("de"); ap.add_argument("vers")
    ap.add_argument("--jour", type=int, default=0)
    ap.add_argument("--meteo", default="mistral")
    ap.add_argument("--poids", nargs=3, type=float, default=(1, 0.5, 1), metavar=("CONSO", "DUREE", "CONFORT"))
    a = ap.parse_args()
    c = Comparateur()
    df, _ = c.variantes(a.ship, a.de, a.vers, a.jour, a.meteo)
    if not len(df):
        print("Aucune variante (trajet trop long, ports incompatibles ou météo non calculée).")
        return
    df, best = c.evaluer(df, dict(zip(CRITERES, a.poids)))
    cols = ["route", "depart", "arrivee", "duree_h", "vitesse", "v_min", "v_max", "carburant_t", "cout",
            "malades", "hs_max", "sure", "pareto", "score"]
    pd.set_option("display.width", 200)
    print(df.sort_values(["sure", "score"], ascending=[False, True])[cols].head(20).to_string(index=False))
    print(f"\n{len(df)} variantes, {int(df.sure.sum())} sûres, {int(df.pareto.sum())} sur le front de Pareto.")
    if best is not None:
        b = df.loc[best]
        print(f"Recommandation : {b.route}, départ {b.depart}, arrivée {b.arrivee}, vitesse {b.vitesse} "
              f"({b.v_min}–{b.v_max} kn) : {b.carburant_t} t de carburant, {b.duree_h} h de mer, "
              f"Hs max {b.hs_max} m, {b.malades} malades.")


if __name__ == "__main__":
    main()
