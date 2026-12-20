"""Front de Pareto par epsilon-contrainte augmentée (AUGMECON, section 6 du doc).

On minimise le coût (f1) sous des contraintes epsilon sur les émissions (f2 <= eps2) et la
satisfaction (f4 >= eps4) ; l'inconfort (f3) reste dans le coût via un poids, ou peut être
plafonné. Chaque point est résolu par génération de colonnes, en repartant des colonnes
déjà trouvées (démarrage à chaud).
"""
import time
import numpy as np
from .cg import column_generation
from .extensions import kpis

# Ancres de la table des gains : poids (CO2 €/t, malades €/malade, satisfaction €/point)
ANCHORS = {
    "cout_min": (0.0, 0.0, 0.0),
    "co2_min": (3000.0, 0.0, 0.0),
    "satisfaction_max": (0.0, 0.0, 60.0),
}


def _point(res, cfg):
    cols = list(res.chosen.values())
    k = kpis(cols, cfg)
    return dict(cost=k["cost"] + cfg.fueleu_penalty_eur_per_g * max(0.0, -k["cb"]), co2=k["co2"],
                sick=k["sick"], sat=k["sat"], calls=k["calls"], fuel_t=k["fuel_t"], ets=k["ets"],
                plans={s: c.describe() for s, c in res.chosen.items()},
                per_ship={s: dict(cost=round(c.cost), co2=round(c.co2, 1), sick=round(c.sick, 1), sat=round(c.sat))
                          for s, c in res.chosen.items()})


def nondominated(points):
    keep = []
    for i, p in enumerate(points):
        dom = False
        for j, q in enumerate(points):
            if i == j:
                continue
            better_eq = q["cost"] <= p["cost"] + 1e-6 and q["co2"] <= p["co2"] + 1e-6 and q["sat"] >= p["sat"] - 1e-6
            strictly = q["cost"] < p["cost"] - 1e-6 or q["co2"] < p["co2"] - 1e-6 or q["sat"] > p["sat"] + 1e-6
            if better_eq and strictly:
                dom = True
                break
        keep.append(not dom)
    return keep


def front(ships, legs, calls, cfg, cap, port_bit, n_co2=4, n_sat=4, log=print, w_sick=None):
    t0 = time.time()
    quiet = lambda *_: None
    w_s = cfg.w_sick if w_sick is None else w_sick
    pool, anchors = [], {}
    for name, (a, b, c) in ANCHORS.items():
        res = column_generation(ships, legs, calls, cfg, cap, port_bit, log=quiet, w=(a, w_s + b, c),
                                init_cols=pool)
        pool = res.columns
        if res.mip.slack > 1e-6:
            log(f"  ancre {name} : capacités dépassées, ignorée")
            continue
        anchors[name] = _point(res, cfg)
        p = anchors[name]
        log(f"  ancre {name:17s} coût {p['cost']:12,.0f} €  CO2 {p['co2']:7,.0f} t  satisfaction {p['sat']:10,.0f}"
            f"  ({len(pool)} colonnes, {time.time() - t0:.0f} s)")
    co2_lo = min(p["co2"] for p in anchors.values())
    co2_hi = max(p["co2"] for p in anchors.values())
    sat_lo = min(p["sat"] for p in anchors.values())
    sat_hi = max(p["sat"] for p in anchors.values())
    r2, r4 = max(co2_hi - co2_lo, 1.0), max(sat_hi - sat_lo, 1.0)
    points = [dict(id=f"A-{n}", origine="ancre", **p) for n, p in anchors.items()]
    k = 0
    for e2 in np.linspace(co2_hi, co2_lo, n_co2):
        for e4 in np.linspace(sat_lo, sat_hi, n_sat):
            k += 1
            eps = {"co2": (float(e2), r2), "sat": (float(e4), r4)}
            res = column_generation(ships, legs, calls, cfg, cap, port_bit, log=quiet, w=(0.0, w_s, 0.0),
                                    eps=eps, init_cols=pool)
            pool = res.columns
            ok = res.mip.status in ("optimal", "feasible") and res.mip.slack < 1e-6
            if not ok:
                log(f"  point {k:2d}  CO2 <= {e2:7,.0f}  satisfaction >= {e4:10,.0f}  : non réalisable")
                continue
            p = _point(res, cfg)
            points.append(dict(id=f"P{k:02d}", origine="epsilon", eps_co2=float(e2), eps_sat=float(e4), **p))
            log(f"  point {k:2d}  CO2 <= {e2:7,.0f}  satisfaction >= {e4:10,.0f}  -> coût {p['cost']:12,.0f} €, "
                f"CO2 {p['co2']:7,.0f} t, satisfaction {p['sat']:10,.0f}  ({len(pool)} col, {time.time() - t0:.0f} s)")
    # dédoublonnage (même triplet) puis filtre de Pareto
    uniq, seen = [], set()
    for p in points:
        key = (round(p["cost"]), round(p["co2"], 1), round(p["sat"]))
        if key not in seen:
            seen.add(key)
            uniq.append(p)
    flags = nondominated(uniq)
    for p, f in zip(uniq, flags):
        p["pareto"] = bool(f)
    return uniq, dict(co2=(co2_lo, co2_hi), sat=(sat_lo, sat_hi), seconds=time.time() - t0, columns=len(pool))
