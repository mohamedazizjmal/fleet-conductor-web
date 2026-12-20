"""Extensions (section 7) et référence naïve (section 9.3)."""
import math
import numpy as np
from .columns import price, make_column


def flt_total(cols, cfg):
    """Objectif de flotte F = somme des J + pénalité FuelEU sur le bilan total."""
    J = sum(c.J for c in cols)
    cb = sum(c.cb for c in cols)
    return J + cfg.fueleu_penalty_eur_per_g * max(0.0, -cb)


def kpis(cols, cfg):
    return dict(F=flt_total(cols, cfg), cost=sum(c.cost for c in cols), co2=sum(c.co2 for c in cols),
                fuel_t=sum(c.fuel_t for c in cols), ets=sum(c.ets for c in cols),
                sick=sum(c.sick for c in cols), sat=sum(c.sat for c in cols),
                cb=sum(c.cb for c in cols), calls=sum(len(c.calls) for c in cols))


def first_come(ships, legs, calls, cfg, cap, port_bit, order=None):
    """Régime "premier arrivé" (7.2) : chaque navire réserve à son tour, sans coordination."""
    order = order or list(ships)
    used, chosen, failed = {}, {}, []
    for s in order:
        m = ships[s]
        forbidden = set()
        for opts in calls[s].values():
            for c in opts:
                for key, coef in c.res:
                    if used.get(key, 0.0) + coef > cap(key) + 1e-9:
                        forbidden.add(key)
        r = price(m, legs[s], calls[s], cfg, port_bit, k=1, forbidden=forbidden)
        if not r:
            failed.append(s)
            continue
        col = r[0][1]
        chosen[s] = col
        for key, coef in col.res.items():
            used[key] = used.get(key, 0.0) + coef
    return chosen, failed


def naive_baseline(col, ship, routes, waves, data, cfg):
    """Même suite d'escales, mais route la plus courte et vitesse de service constante
    (le navire arrive en avance et attend au mouillage)."""
    eu = data.ports["eu_member"].to_dict()
    tot = dict(cost=0.0, co2=0.0, fuel_t=0.0, sick=0.0, J=0.0, cb=0.0, ets=0.0)
    for l in col.legs:
        R = routes[(l.i, l.j)][0]
        dt = 24 * (l.d1 - l.d0) + l.h1 - l.h0
        v = max(ship.v_service, R["length_nm"] / dt)
        v = min(v, ship.vmax)
        idle = max(0.0, dt - R["length_nm"] / v)
        tm = 24 * l.d0 + l.h0 + (np.cumsum(R["dist"]) - R["dist"] / 2) / v
        hs = waves.hs(R["lat"], R["lon"], tm)
        wd = waves.direction(R["lat"], R["lon"], tm)
        res = ship.leg(R["dist"], R["heading"], hs, wd, v, idle, 0.5 * (eu[l.i] + eu[l.j]))
        for k in ("cost", "co2", "fuel_t", "sick", "cb", "ets"):
            tot[k] += res[k]
        tot["J"] += res["cost"] + cfg.w_sick * res["sick"]
    for c in col.calls:
        for k in ("cost", "co2", "fuel_t", "cb", "ets"):
            tot[k] += getattr(c, k)
        tot["J"] += c.J
    tot["sat"] = col.sat
    return tot


def evaluate_under(col, ship, routes, waves, data, cfg):
    """Rejoue un plan (mêmes routes, mêmes vitesses) sous une autre météo.
    Sert à mesurer ce que coûte de ne PAS replanifier quand la météo change."""
    eu = data.ports["eu_member"].to_dict()
    out = dict(cost=0.0, co2=0.0, sick=0.0, unsafe_legs=0, max_hs=0.0, J=0.0)
    for l in col.legs:
        R = routes[(l.i, l.j)][l.route]
        dt = 24 * (l.d1 - l.d0) + l.h1 - l.h0
        v = l.speeds(len(R["dist"])) if hasattr(l, "speeds") else np.full(len(R["dist"]), l.v)
        tau = R["dist"] / v
        idle = max(0.0, dt - float(tau.sum()))
        tm = 24 * l.d0 + l.h0 + np.cumsum(tau) - tau / 2
        hs = waves.hs(R["lat"], R["lon"], tm)
        wd = waves.direction(R["lat"], R["lon"], tm)
        res = ship.leg(R["dist"], R["heading"], hs, wd, v, idle, 0.5 * (eu[l.i] + eu[l.j]))
        out["cost"] += res["cost"]; out["co2"] += res["co2"]; out["sick"] += res["sick"]
        out["J"] += res["cost"] + cfg.w_sick * res["sick"]
        out["max_hs"] = max(out["max_hs"], res["max_hs"])
        out["unsafe_legs"] += int(res["max_hs"] > ship.hs_safety)
    for c in col.calls:
        out["cost"] += c.cost; out["co2"] += c.co2; out["J"] += c.J
    return out


def restrict_for_replan(ships, legs, calls, plan, close_port, close_day, kappa):
    """Replanification (7.3) : on fige le plan avant close_day, on ferme close_port ce jour-là
    et on récompense chaque escale prévue conservée (bonus kappa = coût d'une annulation)."""
    new_legs, new_calls = {}, {}
    for s in ships:
        col = plan[s]
        planned_calls = {(c.port, c.day) for c in col.calls}
        # annonce la veille au matin : les trajets partis avant la veille au soir sont figés,
        # ceux qui partent la veille au soir peuvent changer de destination
        fixed_legs = {(l.i, l.d0, l.h0, l.j, l.d1, l.h1) for l in col.legs if l.d0 < close_day - 1}
        fixed_calls = {(c.port, c.day, c.arr, c.dep, c.ops) for c in col.calls if c.day < close_day}
        L = {}
        for key, opts in legs[s].items():
            d0 = key[1]
            if d0 < close_day - 1:
                opts = [l for l in opts if (l.i, l.d0, l.h0, l.j, l.d1, l.h1) in fixed_legs]
            if opts:
                L[key] = opts
        C = {}
        for key, opts in calls[s].items():
            p, d, a = key
            if d < close_day:
                opts = [c for c in opts if (c.port, c.day, c.arr, c.dep, c.ops) in fixed_calls]
            if p == close_port and d == close_day:
                opts = []
            out = []
            for c in opts:
                if (c.port, c.day) in planned_calls:
                    c = _with_bonus(c, kappa)
                out.append(c)
            if out:
                C[key] = out
        new_legs[s], new_calls[s] = L, C
    return new_legs, new_calls


def _with_bonus(c, kappa):
    from dataclasses import replace
    return replace(c, J=c.J - kappa)
