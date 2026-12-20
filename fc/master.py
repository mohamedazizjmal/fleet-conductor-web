"""Problème maître (section 4) avec OR-Tools.

LP : GLOP (donne les duaux). Entier : SCIP (livré avec OR-Tools).
Chaque ressource partagée devient une ligne <= capacité, avec un écart pénalisé
par big_m pour que le maître restreint soit toujours réalisable.
"""
from dataclasses import dataclass
from ortools.linear_solver import pywraplp
from .columns import cap_of, col_obj

INF = pywraplp.Solver.infinity()


@dataclass
class MasterResult:
    status: str
    obj: float
    x: list
    duals: dict      # clé de ressource -> dual (<= 0)
    sigma: dict      # navire -> dual de convexité
    delta: float     # dual FuelEU (>= 0)
    z_fe: float      # déficit FuelEU de la flotte (g CO2e)
    slack: float     # somme des écarts de capacité (doit être 0)
    eps_duals: dict = None   # duaux des lignes epsilon ("co2", "sick", "sat")


def solve_master(cols, ship_ids, cap, cfg, integer=False, time_limit_s=120, w=None, eps=None, aug=1e-3):
    """w : poids d'objectif (None = J par défaut). eps : {"co2": max, "sick": max, "sat": min}
    -> lignes epsilon de la méthode AUGMECON (écarts s_i récompensés par aug / r_i dans l'objectif)."""
    solver = pywraplp.Solver.CreateSolver("SCIP" if integer else "GLOP")
    if integer:
        solver.SetTimeLimit(int(time_limit_s * 1000))
    lam = [(solver.IntVar(0, 1, "") if integer else solver.NumVar(0, INF, "")) for _ in cols]
    obj = solver.Objective()
    conv = {s: solver.Constraint(1, 1) for s in ship_ids}
    rows, slacks = {}, []
    fe = solver.Constraint(0, INF)
    z = solver.NumVar(0, INF, "z_fe")
    fe.SetCoefficient(z, 1.0)
    obj.SetCoefficient(z, cfg.fueleu_penalty_eur_per_g)
    erows = {}
    for name, (bound, rng) in (eps or {}).items():
        sense = -1.0 if name == "sat" else 1.0          # sat >= borne  <=>  -sat <= -borne
        row = solver.Constraint(sense * bound, sense * bound)
        s_ = solver.NumVar(0, INF, "")                  # écart (récompensé)
        a_ = solver.NumVar(0, INF, "")                  # artificiel (pénalisé) pour la réalisabilité initiale
        row.SetCoefficient(s_, 1.0)
        row.SetCoefficient(a_, -1.0)
        obj.SetCoefficient(s_, -aug * 1e4 / max(rng, 1e-9))
        obj.SetCoefficient(a_, cfg.big_m / max(rng, 1e-9) * 10)
        slacks.append(a_)
        erows[name] = (row, sense)
    for x, c in zip(lam, cols):
        obj.SetCoefficient(x, col_obj(c, w))
        for name, (row, sense) in erows.items():
            row.SetCoefficient(x, sense * {"co2": c.co2, "sick": c.sick, "sat": c.sat}[name])
        conv[c.ship].SetCoefficient(x, 1.0)
        fe.SetCoefficient(x, c.cb)
        for key, coef in c.res.items():
            row = rows.get(key)
            if row is None:
                row = solver.Constraint(-INF, float(cap_of(key, cap)))
                s = solver.NumVar(0, INF, "")
                row.SetCoefficient(s, -1.0)
                obj.SetCoefficient(s, cfg.big_m)
                slacks.append(s)
                rows[key] = row
            row.SetCoefficient(x, coef)
    obj.SetMinimization()
    st = solver.Solve()
    name = {pywraplp.Solver.OPTIMAL: "optimal", pywraplp.Solver.FEASIBLE: "feasible"}.get(st, f"status{st}")
    xs = [v.solution_value() for v in lam]
    if integer:
        duals, sigma, delta, ed = {}, {}, 0.0, {}
    else:
        duals = {k: r.dual_value() for k, r in rows.items()}
        sigma = {s: c.dual_value() for s, c in conv.items()}
        delta = fe.dual_value()
        ed = {n: sense * r.dual_value() for n, (r, sense) in erows.items()}
    return MasterResult(name, obj.Value(), xs, duals, sigma, delta, z.solution_value(),
                        sum(s.solution_value() for s in slacks), ed)
