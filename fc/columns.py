"""Colonnes (itinéraires) et sous-problème de pricing (sections 3.2 à 3.5).

Le temps est structuré comme une vraie croisière : on quitte une escale le soir
(dep_hours), on arrive le matin (arr_hours), avec 1 ou 2 nuits de navigation.
Le sous-problème est une programmation dynamique jour par jour, avec un ensemble
de ports visités (élémentarité) et une dominance par inclusion.
"""
from dataclasses import dataclass, field
import math
import zlib
import pandas as pd


@dataclass
class CallOption:
    port: str
    day: int
    arr: int
    dep: int
    mode: str
    ops: bool
    cost: float        # carburant/électricité + ETS + taxes portuaires (€)
    fees: float
    co2: float
    fuel_t: float
    ets: float
    elec_mwh: float
    cb: float
    sat: float         # points de satisfaction
    J: float           # coût agrégé : cost - w_sat * sat
    res: tuple         # ((clé de ressource, coefficient), ...)


@dataclass
class Column:
    ship: str
    legs: list
    calls: list
    J: float
    cost: float
    fees: float
    fuel_t: float
    co2: float
    ets: float
    elec_mwh: float
    sick: float
    sat: float
    cb: float
    res: dict = field(default_factory=dict)

    @property
    def key(self):
        return (self.ship,
                tuple((l.i, l.j, l.d0, l.h0, l.d1, l.h1) for l in self.legs),
                tuple((c.port, c.day, c.arr, c.dep, c.ops) for c in self.calls))

    def describe(self):
        parts = [self.legs[0].i + f" (J0 {self.legs[0].h0}h)"]
        for c in self.calls:
            parts.append(f"{c.port} J{c.day} {c.arr}h-{c.dep}h" + (" OPS" if c.ops else "")
                         + (" mouillage" if c.mode == "mouillage" else ""))
        parts.append(self.legs[-1].j + f" (J{self.legs[-1].d1} {self.legs[-1].h1}h)")
        return " -> ".join(parts)


class Capacities(dict):
    """Capacité résiduelle de chaque ressource partagée (membres de droite du maître).

    La flotte étudiée n'est pas seule : d'autres compagnies occupent déjà une partie
    des quais, des quotas et des prises. Ce trafic de fond est SYNTHÉTIQUE et
    déterministe : une part f_p de la capacité, croissante avec l'attractivité du port,
    modulée par jour. À remplacer par les plannings réels d'escales (autorités portuaires).
    """

    def __init__(self, ports: pd.DataFrame, background: bool = True, scale: float = 1.0):
        super().__init__()
        self.background = background
        self.scale = scale
        self.f, self.phase = {}, {}
        for i, (p, r) in enumerate(ports.iterrows()):
            self[("berth", p)] = r["cruise_berths"]
            if not pd.isna(r["max_ships_per_day"]):
                self[("ships", p)] = r["max_ships_per_day"]
            if not pd.isna(r["max_megaships_per_day"]):
                self[("mega", p)] = r["max_megaships_per_day"]
            if not pd.isna(r["max_pax_per_day"]):
                self[("pax", p)] = r["max_pax_per_day"]
            if r["shore_power_connectors"] > 0:
                self[("ops", p)] = r["shore_power_connectors"]
            self.f[p] = min(max(0.12 * r["attractiveness"] - 0.45, 0.0) * scale, 0.9)
            # décalage journalier du trafic de fond : donnée du port (colonne phase_trafic), pour que le
            # résultat ne dépende pas de l'ordre de chargement des ports (CSV ou Neo4j)
            ph = r.get("phase_trafic") if hasattr(r, "get") else None
            self.phase[p] = int(ph) if ph is not None and not pd.isna(ph) else zlib.crc32(p.encode()) % 11

    def occupancy(self, p, day):
        """Part de la capacité déjà prise par les autres compagnies ce jour-là."""
        if not self.background:
            return 0.0
        u = 0.85 + 0.25 * math.sin(1.7 * day + self.phase[p])
        return self.f[p] * u

    def __call__(self, key):
        kind, p, t = key
        day = t // 24 if kind in ("berth", "ops") else t
        base = self[(kind, p)]
        return max(0.0, base - round(base * self.occupancy(p, day)))


def capacities(ports: pd.DataFrame, background: bool = True, scale: float = 1.0) -> Capacities:
    return Capacities(ports, background, scale)


def cap_of(key, cap):
    return cap(key)


def build_call_options(m, data, cfg, cap):
    """{(port, day, arr): [CallOption, ...]} pour le navire m."""
    out = {}
    for (s, p), mode in data.compat.items():
        if s != m.id or p in (m.home, m.end):
            continue
        r = data.ports.loc[p]
        min_stay = r["min_stay_h"]
        eu = bool(r["eu_member"])
        for d in range(1, cfg.horizon_days):
            for a in cfg.arr_hours:
                for h in cfg.dep_hours:
                    hours = h - a
                    if hours < min_stay:
                        continue
                    ops_choices = [False]
                    if mode == "quai" and m.shore_power and ("ops", p) in cap:
                        ops_choices.append(True)
                    for ops in ops_choices:
                        e = m.call(hours, eu, ops)
                        fees = float(r["port_fee_eur_per_gt"]) * m.gt
                        sat = float(r["attractiveness"]) * m.pax * (cfg.tender_sat_factor if mode == "mouillage" else 1.0)
                        res = []
                        if mode == "quai":
                            res += [(("berth", p, 24 * d + t), 1.0) for t in range(a, h)]
                        if ("ships", p) in cap:
                            res.append((("ships", p, d), 1.0))
                        if ("mega", p) in cap and m.mega:
                            res.append((("mega", p, d), 1.0))
                        if ("pax", p) in cap:
                            res.append((("pax", p, d), float(m.pax)))
                        if ops:
                            res += [(("ops", p, 24 * d + t), 1.0) for t in range(a, h)]
                        cost = e["cost"] + fees
                        out.setdefault((p, d, a), []).append(CallOption(
                            p, d, a, h, mode, ops, cost, fees, e["co2"], e["fuel_t"], e["ets"],
                            e["elec_mwh"], e["cb"], sat, cost - cfg.w_sat * sat, tuple(res)))
    return out


class _Label:
    __slots__ = ("c", "mask", "prev", "leg", "call")

    def __init__(self, c, mask, prev, leg, call):
        self.c, self.mask, self.prev, self.leg, self.call = c, mask, prev, leg, call


def _insert(lst, new):
    for L in lst:
        if L.c <= new.c + 1e-9 and (L.mask & ~new.mask) == 0:
            return False
    lst[:] = [L for L in lst if not (new.c <= L.c + 1e-9 and (new.mask & ~L.mask) == 0)]
    lst.append(new)
    return True


def make_column(m, legs, calls, cfg):
    res = {}
    for c in calls:
        for k, v in c.res:
            res[k] = res.get(k, 0.0) + v
    return Column(
        ship=m.id, legs=legs, calls=calls,
        J=sum(l.J for l in legs) + sum(c.J for c in calls),
        cost=sum(l.cost for l in legs) + sum(c.cost for c in calls),
        fees=sum(c.fees for c in calls),
        fuel_t=sum(l.fuel_t for l in legs) + sum(c.fuel_t for c in calls),
        co2=sum(l.co2 for l in legs) + sum(c.co2 for c in calls),
        ets=sum(l.ets for l in legs) + sum(c.ets for c in calls),
        elec_mwh=sum(c.elec_mwh for c in calls),
        sick=sum(l.sick for l in legs),
        sat=sum(c.sat for c in calls),
        cb=sum(l.cb for l in legs) + sum(c.cb for c in calls),
        res=res)


def leg_obj(l, w):
    """Coût d'un trajet selon les poids w = (co2, malades, satisfaction) ; None = poids par défaut (J)."""
    return l.J if w is None else l.cost + w[0] * l.co2 + w[1] * l.sick


def call_obj(c, w):
    return c.J if w is None else c.cost + w[0] * c.co2 - w[2] * c.sat


def col_obj(col, w):
    return col.J if w is None else col.cost + w[0] * col.co2 + w[1] * col.sick - w[2] * col.sat


def price(m, legs_by_key, calls_by_key, cfg, port_bit, duals=None, sigma=0.0, delta=0.0, k=5,
          forbidden=None, w=None):
    """Plus court chemin élémentaire en coût réduit pour le navire m.

    duals : {clé de ressource: dual (<= 0)} ; delta : dual FuelEU (>= 0) ;
    forbidden : ensemble de clés de ressource interdites (régime "premier arrivé") ;
    w : poids (CO2, malades, satisfaction) qui remplacent ceux de J (mode epsilon-contrainte).
    Retourne [(coût réduit, Column)] triés, au plus k colonnes.
    """
    duals = duals or {}
    H = cfg.horizon_days
    call_rc = {}

    def rc_call(c):
        v = call_rc.get(id(c))
        if v is None:
            if forbidden and any(key in forbidden for key, _ in c.res):
                v = math.inf
            else:
                v = call_obj(c, w) - delta * c.cb - sum(duals.get(key, 0.0) * coef for key, coef in c.res)
            call_rc[id(c)] = v
        return v

    buckets = [dict() for _ in range(H + 1)]
    for h in cfg.dep_hours:
        buckets[0][(h, m.home, 0)] = [_Label(0.0, 0, None, None, None)]
    terms = []
    for d in range(H):
        for (h, p, n), labels in buckets[d].items():
            opts = legs_by_key.get((p, d, h), ())
            for L in labels:
                for leg in opts:
                    c1 = L.c + leg_obj(leg, w) - delta * leg.cb
                    if leg.d1 == H:
                        if leg.j == m.end and n >= cfg.min_calls:
                            terms.append((c1 - sigma, L, leg))
                        continue
                    j = leg.j
                    if j == m.home or j == m.end or n >= cfg.max_calls:
                        continue
                    bit = port_bit[j]
                    if L.mask & bit:
                        continue
                    for c in calls_by_key.get((j, leg.d1, leg.h1), ()):
                        c2 = c1 + rc_call(c)
                        if c2 == math.inf:
                            continue
                        key = (c.dep, j, n + 1)
                        _insert(buckets[leg.d1].setdefault(key, []), _Label(c2, L.mask | bit, L, leg, c))
    terms.sort(key=lambda t: t[0])
    out, seen = [], set()
    for rc, L, last_leg in terms:
        legs, calls = [last_leg], []
        while L.prev is not None:
            legs.append(L.leg)
            calls.append(L.call)
            L = L.prev
        col = make_column(m, legs[::-1], calls[::-1], cfg)
        if col.key in seen:
            continue
        seen.add(col.key)
        out.append((rc, col))
        if len(out) >= k:
            break
    return out
