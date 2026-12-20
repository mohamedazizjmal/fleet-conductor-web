"""Boucle de génération de colonnes + price-and-branch (section 5)."""
import time
from dataclasses import dataclass, field
from .columns import price, col_obj
from .master import solve_master


@dataclass
class CGResult:
    columns: list
    lp: object
    mip: object
    chosen: dict                 # navire -> Column
    solo: dict                   # navire -> Column (meilleur itinéraire seul, duaux nuls)
    lb: float
    history: list = field(default_factory=list)
    seconds: float = 0.0

    @property
    def gap(self):
        return (self.mip.obj - self.lb) / max(1.0, abs(self.mip.obj))


def effective_w(w, cfg, lp):
    """Poids vus par le pricing : poids de l'objectif corrigés par les duaux des lignes epsilon."""
    base = (0.0, cfg.w_sick, cfg.w_sat) if w is None else w
    ed = (lp.eps_duals or {}) if lp is not None else {}
    if not ed and w is None:
        return None
    return (base[0] - ed.get("co2", 0.0), base[1] - ed.get("sick", 0.0), base[2] + ed.get("sat", 0.0))


def reduced_cost(col, lp, w=None, cfg=None):
    ed = lp.eps_duals or {}
    rc = col_obj(col, w) - lp.sigma[col.ship] - lp.delta * col.cb
    rc -= ed.get("co2", 0.0) * col.co2 + ed.get("sick", 0.0) * col.sick + ed.get("sat", 0.0) * col.sat
    rc -= sum(lp.duals.get(k, 0.0) * v for k, v in col.res.items())
    return rc


def column_generation(ships, legs, calls, cfg, cap, port_bit, log=print, smoothing=0.0, w=None, eps=None,
                      init_cols=None):
    t0 = time.time()
    cols, keys = [], set()

    def add(c):
        if c.key not in keys:
            keys.add(c.key)
            cols.append(c)
            return True
        return False

    # ressources déjà saturées par le trafic de fond : interdites d'emblée (pas de ligne dans le maître)
    # (par navire : un quota de passagers peut être fermé à un grand navire et ouvert à un petit)
    closed = {s: {key for opts in calls[s].values() for c in opts for key, coef in c.res
                  if cap(key) < coef - 1e-9} for s in ships}
    for c in init_cols or []:          # démarrage à chaud (front de Pareto)
        add(c)
    solo = {}
    for s, m in ships.items():
        r = price(m, legs[s], calls[s], cfg, port_bit, k=cfg.cols_per_ship, forbidden=closed[s], w=w)
        if not r:
            raise RuntimeError(f"aucun itinéraire réalisable pour {s}")
        solo[s] = r[0][1]
        for _, c in r:
            add(c)
    hist, lb, prev = [], -float("inf"), None
    lp = None
    for it in range(cfg.max_cg_iter):
        lp = solve_master(cols, list(ships), cap, cfg, w=w, eps=eps)
        duals, sig, dlt = lp.duals, lp.sigma, lp.delta
        we = effective_w(w, cfg, lp)
        if smoothing and prev is not None:   # lissage de Wentges (section 5.5)
            a = smoothing
            duals = {k: a * prev[0].get(k, 0.0) + (1 - a) * v for k, v in duals.items()}
            dlt = a * prev[2] + (1 - a) * dlt
        prev = (lp.duals, lp.sigma, lp.delta)
        new, best = 0, {}
        for s, m in ships.items():
            r = price(m, legs[s], calls[s], cfg, port_bit, duals=duals, sigma=sig[s], delta=dlt,
                      k=cfg.cols_per_ship, forbidden=closed[s], w=we)
            best[s] = r[0][0] if r else 0.0
            for rc, c in r:
                if rc < -cfg.rc_tol and add(c):
                    new += 1
        lb = max(lb, lp.obj + sum(min(0.0, v) for v in best.values()))
        gap = (lp.obj - lb) / max(1.0, abs(lp.obj))
        hist.append(dict(it=it, lp=lp.obj, lb=lb, gap=gap, new=new, ncols=len(cols), slack=lp.slack,
                         t=time.time() - t0))
        log(f"  it {it:3d}  LP {lp.obj:14,.0f}  LB {lb:14,.0f}  écart {gap:8.2e}  +{new:3d} col  "
            f"({len(cols)} col, écarts capacité {lp.slack:.1f})")
        if new == 0 or gap < cfg.gap_tol:
            break
    lp = solve_master(cols, list(ships), cap, cfg, w=w, eps=eps)
    mip = solve_master(cols, list(ships), cap, cfg, integer=True, w=w, eps=eps)
    chosen = {}
    for x, c in zip(mip.x, cols):
        if x > 0.5:
            chosen[c.ship] = c
    return CGResult(cols, lp, mip, chosen, solo, lb, hist, time.time() - t0)
