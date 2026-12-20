"""Niveau mer (section 3.1) : options de trajet port à port pour chaque navire.

Une option = (i, j, jour de départ, heure de départ, jour d'arrivée, heure d'arrivée).
Pour chaque option on optimise la NAVIGATION :

  1. la route : 3 routes statiques (la plus courte, évite la houle moyenne, variante)
     + une route de routage météo recalculée pour CHAQUE heure de départ (fc/grid.py,
     Dijkstra dépendant du temps) ;
  2. la vitesse, tronçon par tronçon : l'horaire impose la durée T du trajet ; on résout
         min  sum_k a_k d_k v_k²   s.c.  sum_k d_k / v_k = T,  vmin <= v_k <= vmax
     avec a_k = k (1 + beta Hs_k² (1 + cos)/2) la résistance du tronçon k (carburant de
     propulsion = a_k d_k v_k²). Le lagrangien donne v_k = c * a_k^(-1/3) : on ralentit
     là où la mer est forte et on rattrape le temps en mer calme ;
  3. le risque météo (si cfg.incertitude) : coût ESPÉRÉ sur un ensemble de prévisions,
     et P(Hs > seuil de sécurité du navire) <= alpha.

On garde la combinaison (route, profil de vitesse) de coût agrégé minimal
(coût + w_sick x malades). Les routes qui dépassent le seuil de sécurité Hs sont exclues.
"""
from dataclasses import dataclass
from typing import Optional
import numpy as np


@dataclass
class LegOption:
    ship: str
    i: str
    j: str
    d0: int
    h0: int
    d1: int
    h1: int
    route: int          # index de la route retenue dans routes[(i, j)]
    v: float            # vitesse moyenne en route (nœuds)
    dist: float
    fuel_t: float
    co2: float
    cost: float         # carburant + ETS (€)
    ets: float
    cb: float           # bilan FuelEU (g CO2e)
    sick: float
    max_hs: float
    J: float            # coût agrégé du trajet
    vprof: Optional[np.ndarray] = None   # vitesse par tronçon (None = vitesse constante v)
    p_unsafe: float = 0.0                # probabilité de dépasser le seuil de sécurité (ensemble)

    def speeds(self, n):
        return np.full(n, self.v) if self.vprof is None else self.vprof.astype(float)


def speed_profile(a, d, T, vmin, vmax, theta=1.0):
    """Profil de vitesse optimal à horaire imposé (voir l'en-tête).

    theta = 1 : optimum carburant exact ; theta < 1 : profil plus lisse (moins de temps
    passé dans la houle, donc moins de mal de mer). Les bornes vmin / vmax sont traitées
    par remplissage : on fixe les tronçons hors bornes et on réajuste les autres.
    Retourne None si l'horaire est intenable.
    """
    w = a ** (-theta / 3.0)
    v = np.empty_like(d)
    fixed = np.zeros(len(d), bool)
    for _ in range(len(d) + 1):
        free = ~fixed
        if not free.any():
            return v
        T_free = T - (d[fixed] / v[fixed]).sum()
        if T_free <= 0:
            return None
        c = (d[free] / w[free]).sum() / T_free
        v[free] = c * w[free]
        lo = free & (v < vmin)
        hi = free & (v > vmax)
        if not lo.any() and not hi.any():
            return v
        v[lo] = vmin
        v[hi] = vmax
        fixed |= lo | hi
    return v


ROUTE_KINDS = ("la plus courte", "évite la houle", "variante")


def build_routes(grid, data, waves, cfg, horizon_h):
    pc = {p: grid.snap(r["lat"], r["lon"]) for p, r in data.ports.iterrows()}
    ts = np.arange(0, horizon_h + 1, 6.0)
    hs_mean = np.mean([waves.hs(grid.cell_lat, grid.cell_lon, t) for t in ts], axis=0)
    raw = grid.routes(pc, hs_mean=hs_mean)
    routes, keys = {}, {}
    for (i, j), cand in raw.items():
        base = cand[0]
        if grid.describe(base)["length_nm"] > 950:
            continue
        cand = cand + [grid.variant(base, pc[i], pc[j])]
        kinds = list(ROUTE_KINDS[: len(cand) - 1]) + ["variante"] if len(cand) < 3 else list(ROUTE_KINDS)
        uniq, seen = [], {}
        for c, kind in zip(cand, kinds):
            if c is None:
                continue
            key = tuple(c)
            if key not in seen:
                seen[key] = len(uniq)
                R = grid.describe(c)
                R["kind"], R["deps"] = kind, None
                uniq.append(R)
        routes[(i, j)] = uniq[: cfg.n_routes]
        keys[(i, j)] = {k: v for k, v in seen.items() if v < cfg.n_routes}
    if getattr(cfg, "routage_dynamique", False):
        dep_times = [24 * d0 + h0 for d0 in range(cfg.horizon_days) for h0 in cfg.dep_hours]
        hs_block = float(data.ships["hs_safety_max_m"].min())
        dyn = grid.dynamic_routes(pc, list(routes), waves, dep_times, cfg.v_routage_kn, hs_block=hs_block)
        for (i, j, t0), path in dyn.items():
            key = tuple(path)
            k = keys[(i, j)].get(key)
            if k is None:
                R = grid.describe(path)
                R["kind"], R["deps"] = "routage météo", {t0}
                keys[(i, j)][key] = len(routes[(i, j)])
                routes[(i, j)].append(R)
            elif routes[(i, j)][k]["deps"] is not None:
                routes[(i, j)][k]["deps"].add(t0)
            # sinon : déjà une route statique, disponible à toute heure
    return routes, pc


def _times(t0, dist, v):
    """Heure de passage au milieu de chaque tronçon (v scalaire ou par tronçon)."""
    tau = dist / v
    return t0 + np.cumsum(tau) - tau / 2


def _evaluate(m, R, t0, dt, v, waves, ens, phi, cfg):
    """Évalue un couple (route, profil de vitesse). Retourne (critère, résultat) ou None si interdit."""
    tm = _times(t0, R["dist"], v)
    idle = max(0.0, dt - float((R["dist"] / v).sum()))
    if ens is None:
        hs = waves.hs(R["lat"], R["lon"], tm)
        if hs.max() > m.hs_safety:
            return None
        wd = waves.direction(R["lat"], R["lon"], tm)
        res = m.leg(R["dist"], R["heading"], hs, wd, v, idle, phi)
        res["p_unsafe"] = 0.0
        return res["cost"] + cfg.w_sick * res["sick"], res
    hsK, wdK = ens.batch(R["lat"], R["lon"], tm)
    rk = m.leg_batch(R["dist"], R["heading"], hsK, wdK, v, idle, phi)
    p_unsafe = float((rk["max_hs"] > m.hs_safety).mean())
    if p_unsafe > cfg.alpha_securite:
        return None
    res = {k: float(np.mean(rk[k])) for k in ("fuel_t", "co2", "cost", "ets", "cb", "sick")}
    res["max_hs"] = float(np.quantile(rk["max_hs"], 0.9))      # Hs max « P90 » sur l'ensemble
    res["p_unsafe"] = p_unsafe
    return res["cost"] + cfg.w_sick * res["sick"], res


def build_leg_options(ships, data, routes, waves, cfg, ensemble=None):
    """Retourne {ship_id: {(i, d0, h0): [LegOption, ...]}} et le nombre d'options.

    ensemble : ForecastEnsemble (fc/uncertainty.py) ; si fourni (ou si cfg.incertitude),
    les trajets sont choisis sur le coût espéré avec contrainte de sécurité probabiliste.
    """
    if ensemble is None and getattr(cfg, "incertitude", False):
        from fc.uncertainty import ForecastEnsemble
        ensemble = ForecastEnsemble.from_cfg(waves, cfg)
    variable = getattr(cfg, "vitesse_variable", False)
    H = cfg.horizon_days
    eu = data.ports["eu_member"].to_dict()
    by_ship = {s: {} for s in ships}
    count = 0
    for (i, j), rlist in routes.items():
        users = [s for s, m in ships.items()
                 if ((s, i) in data.compat or i == m.home) and ((s, j) in data.compat or j == m.end)]
        if not users:
            continue
        phi = 0.5 * (eu[i] + eu[j])
        L0 = rlist[0]["length_nm"]
        for d0 in range(H):
            for h0 in cfg.dep_hours:
                t0 = 24 * d0 + h0
                rr = [(r, R) for r, R in enumerate(rlist) if R.get("deps") is None or t0 in R["deps"]]
                for n in range(1, cfg.max_nights_per_leg + 1):
                    d1 = d0 + n
                    if d1 > H:
                        continue
                    if n >= 2 and L0 < 200:      # pas de jour de mer pour un saut de puce
                        continue
                    for h1 in cfg.arr_hours:
                        dt = 24 * n + h1 - h0
                        for s in users:
                            m = ships[s]
                            best = None
                            for r, R in rr:
                                v_need = R["length_nm"] / dt
                                if v_need > m.vmax:
                                    continue
                                v0 = max(v_need, m.vmin)
                                profiles = [np.full(len(R["dist"]), v0)]
                                if variable and v_need > m.vmin * 1.001:
                                    # résistance de chaque tronçon lue à vitesse constante
                                    tm = _times(t0, R["dist"], v0)
                                    hs = waves.hs(R["lat"], R["lon"], tm)
                                    cos = np.cos(np.radians(waves.direction(R["lat"], R["lon"], tm) - R["heading"]))
                                    a = m.k * (1 + m.beta * hs ** 2 * (1 + cos) / 2)
                                    for theta in (1.0, 0.5):
                                        vp = speed_profile(a, R["dist"], dt, m.vmin, m.vmax, theta)
                                        if vp is not None:
                                            profiles.append(vp)
                                for k, v in enumerate(profiles):
                                    ev = _evaluate(m, R, t0, dt, v, waves, ensemble, phi, cfg)
                                    if ev is None:
                                        continue
                                    J, res = ev
                                    if best is None or J < best.J:
                                        sail_h = float((R["dist"] / v).sum())
                                        best = LegOption(s, i, j, d0, h0, d1, h1, r, R["length_nm"] / sail_h,
                                                         R["length_nm"], res["fuel_t"], res["co2"], res["cost"],
                                                         res["ets"], res["cb"], res["sick"], res["max_hs"], J,
                                                         None if k == 0 else v.astype(np.float32),
                                                         res["p_unsafe"])
                            if best is not None:
                                by_ship[s].setdefault((i, d0, h0), []).append(best)
                                count += 1
    return by_ship, count
