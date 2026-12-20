"""Simulateur « Et si… ? » : recalcule le plan optimal de la flotte pour une situation choisie.

Leviers : météo de la semaine, saison (occupation des ports par les autres compagnies), prix du carburant,
prix du CO2 (EU ETS), valeur d'un point de satisfaction, fermeture de ports (un jour ou toute la semaine).
Le plan obtenu est comparé au plan de référence de la même météo (sans aucun levier modifié).
Utilisé par l'onglet « Simulateur » du tableau de bord ; utilisable aussi en ligne de commande :

    python -m fc.simulate --meteo mistral --fermer NAP:3 --carburant 1.3
"""
import argparse
import copy
import os
import threading
import time

from fc.cg import column_generation
from fc.columns import build_call_options, capacities
from fc.config import Config
from fc.data import load_csv
from fc.extensions import kpis
from fc.grid import SeaGrid
from fc.legs import build_leg_options
from fc.physics import ShipModel

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULTS = dict(meteo="calme", saison=1.0, carburant=1.0, ets=70.0, satisfaction=1.0, fermetures=[])
_CACHE = {}
_LOCK = threading.RLock()


def _base():
    """Données, grille et navires chargés une seule fois par processus."""
    with _LOCK:
        if "base" not in _CACHE:
            cfg = Config()
            data = load_csv(os.path.join(ROOT, cfg.data_dir))
            grid = SeaGrid(cfg)
            _CACHE["base"] = (cfg, data, grid)
        return _CACHE["base"]


def _routes(meteo, log):
    """Routes candidates et météo (cache disque de run.py, sinon calcul : quelques minutes la première fois)."""
    with _LOCK:
        if meteo not in _CACHE:
            import run                                      # noqa: WPS433 (même logique que run.py)
            cfg, data, grid = _base()
            ships = {s: ShipModel(data.ships.loc[s], data.fuels, cfg) for s in cfg.ship_ids}
            if not os.path.exists(os.path.join(ROOT, "results", f"cache_{meteo}.pkl")):
                log("Première utilisation de cette météo : calcul des routes (quelques minutes)…")
            waves, routes, legs = run.prepare(cfg, data, grid, ships, meteo, os.path.join(ROOT, "results"))
            _CACHE[meteo] = (waves, routes, legs)
        return _CACHE[meteo]


def _closed(fermetures):
    """[('NAP', 3), ('VCE', None)] -> ensemble de (port, jour) ; jour None = toute la semaine."""
    out = []
    for f in fermetures or []:
        if isinstance(f, str):
            p, _, d = f.partition(":")
            f = (p.strip().upper(), int(d) if d.strip() else None)
        out.append((f[0], None if f[1] in (None, "", "all") else int(f[1])))
    return out


def solve(spec, log=print):
    """spec : dict avec les clés de DEFAULTS. Retourne un dict (indicateurs, itinéraires, secondes, erreur)."""
    sp = dict(DEFAULTS, **{k: v for k, v in (spec or {}).items() if v is not None})
    t0 = time.time()
    cfg0, data0, grid = _base()
    log("Chargement des routes et de la météo…")
    waves, routes, legs0 = _routes(sp["meteo"], log)

    cfg, data = copy.deepcopy(cfg0), copy.copy(data0)
    cfg.ets_price = float(sp["ets"])
    cfg.w_sat = cfg0.w_sat * float(sp["satisfaction"])
    data.fuels = data0.fuels.copy()
    data.fuels["price_usd_per_t"] = data0.fuels["price_usd_per_t"] * float(sp["carburant"])
    ships = {s: ShipModel(data.ships.loc[s], data.fuels, cfg) for s in cfg.ship_ids}

    default_costs = sp["carburant"] == 1.0 and float(sp["ets"]) == cfg0.ets_price
    if default_costs:
        legs = legs0
    else:
        log("Recalcul du coût des 70 000 options de trajet avec les nouveaux prix…")
        legs, _ = build_leg_options(ships, data, routes, waves, cfg)

    cap = capacities(data.ports, background=True, scale=float(sp["saison"]))
    calls = {s: build_call_options(m, data, cfg, cap) for s, m in ships.items()}
    closed = _closed(sp["fermetures"])
    if closed:
        for s in calls:
            calls[s] = {k: v for k, v in calls[s].items()
                        if not any(k[0] == p and (d is None or k[1] == d) for p, d in closed)}
        homes = {ships[s].home for s in ships} | {ships[s].end for s in ships}
        blocked = sorted({p for p, d in closed if p in homes and (d is None or d in (0, cfg.horizon_days))})
        if blocked:
            return dict(ok=False, erreur=f"{', '.join(blocked)} est un port de départ ou d'arrivée de croisière : "
                                         "le fermer le jour 0, le jour 7 ou toute la semaine rend la croisière impossible.",
                        spec=sp)

    log("Génération de colonnes : recherche du plan optimal…")
    bits = {p: 1 << i for i, p in enumerate(data.ports.index)}
    try:
        res = column_generation(ships, legs, calls, cfg, cap, bits,
                                log=lambda m: log("  " + m.strip()) if "it " in m else None)
    except Exception as e:                                  # noqa: BLE001
        return dict(ok=False, erreur=f"Aucun plan n'a pu être calculé : {e}", spec=sp)
    k = kpis(list(res.chosen.values()), cfg)
    slack = getattr(res.mip, "slack", 0) or 0
    itin = {s: [dict(port=c.port, jour=c.day, arrivee=c.arr, depart=c.dep, mode=c.mode) for c in col.calls]
            for s, col in res.chosen.items()}
    per_ship = {s: dict(cost=c.cost, co2=c.co2, sick=c.sick, sat=c.sat) for s, c in res.chosen.items()}
    log(f"Terminé en {time.time() - t0:.0f} s : F = {k['F']:,.0f} €, écart à la borne {res.gap:.1e}.")
    return dict(ok=slack < 1e-6, erreur="" if slack < 1e-6 else
                "Les capacités des ports ne peuvent pas toutes être respectées dans cette situation.",
                spec=sp, kpi=k, itineraires=itin, navires=per_ship, ecart=res.gap,
                secondes=round(time.time() - t0, 1), iterations=len(res.history))


class Job:
    """Calcul en arrière-plan, suivi par le tableau de bord (journal + résultat)."""

    def __init__(self):
        self.lines, self.result, self.running, self.spec = [], None, False, None

    def start(self, spec):
        if self.running:
            return False
        self.lines, self.result, self.running, self.spec = [], None, True, spec

        def work():
            try:
                self.result = solve(spec, log=self.lines.append)
            except Exception as e:                          # noqa: BLE001
                self.result = dict(ok=False, erreur=f"Erreur pendant le calcul : {e}", spec=spec)
            finally:
                self.running = False
        threading.Thread(target=work, daemon=True).start()
        return True


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--meteo", default="calme")
    ap.add_argument("--saison", type=float, default=1.0, help="occupation des ports (1.4 = haute saison)")
    ap.add_argument("--carburant", type=float, default=1.0, help="facteur sur le prix des carburants")
    ap.add_argument("--ets", type=float, default=70.0, help="prix du CO2 en €/t")
    ap.add_argument("--satisfaction", type=float, default=1.0)
    ap.add_argument("--fermer", nargs="*", default=[], help="PORT:JOUR ou PORT (toute la semaine), ex. NAP:3")
    a = ap.parse_args()
    r = solve(dict(meteo=a.meteo, saison=a.saison, carburant=a.carburant, ets=a.ets, satisfaction=a.satisfaction,
                   fermetures=a.fermer))
    if not r.get("kpi"):
        print(r["erreur"])
        return
    k = r["kpi"]
    print(f"Coût {k['cost']:,.0f} €, CO2 {k['co2']:,.0f} t, malades {k['sick']:.0f}, {k['calls']} escales")
    for s, cs in r["itineraires"].items():
        print(f"  {s} : " + " → ".join(f"J{c['jour']} {c['port']}" for c in cs))


if __name__ == "__main__":
    main()
