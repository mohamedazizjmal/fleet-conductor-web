"""Le graphe de connaissances Neo4j, reconstruit sans serveur Neo4j (pour l'onglet « Graphe » du tableau de bord).

Partie statique : mêmes règles que data/import.cypher (nœuds, relations directes et relations dérivées 9a-9d).
Partie résultats : on « rejoue » results/<scénario>/writeback.cypher, exactement les requêtes envoyées à Neo4j
par  python tools/neo4j_tools.py writeback.  Le graphe affiché est donc celui de la base Neo4j.

    python -m fc.graphe            # compte les nœuds et relations (à comparer avec  neo4j_tools.py check)
"""
import os
import re
from functools import lru_cache

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# couleurs proches de celles de Neo4j Browser, adaptées au fond sombre
COULEURS = dict(Ship="#00e5ff", Port="#ff8c00", Fuel="#ff2d95", Company="#a78bfa", Basin="#8fa8c4",
                WeatherZone="#4fc3f7", RegulatoryZone="#ffd24a", Regulation="#f48fb1", Capacity="#80cbc4",
                Scenario="#ffffff", Itinerary="#00e676", Leg="#b2ff59", Slot="#ff5252")
LEGENDE = dict(Ship="navire", Port="port", Fuel="carburant", Company="armateur", Basin="bassin",
               WeatherZone="zone météo", RegulatoryZone="zone réglementaire", Regulation="réglementation",
               Capacity="capacité d'un port", Scenario="scénario", Itinerary="itinéraire optimal",
               Leg="trajet en mer", Slot="créneau saturé")


class Graphe:
    def __init__(self):
        self.nodes = {}      # id -> dict(label, props)
        self.edges = {}      # (src, type, dst, clé) -> props

    def node(self, label, key, props=None):
        nid = f"{label}:{key}"
        n = self.nodes.setdefault(nid, dict(label=label, props={}))
        if props:
            n["props"].update({k: v for k, v in props.items() if v is not None and not (isinstance(v, float) and v != v)})
        return nid

    def edge(self, a, typ, b, props=None, key=""):
        e = self.edges.setdefault((a, typ, b, key), {})
        if props:
            e.update(props)
        return e

    def copy(self):
        g = Graphe()
        g.nodes = {k: dict(label=v["label"], props=dict(v["props"])) for k, v in self.nodes.items()}
        g.edges = {k: dict(v) for k, v in self.edges.items()}
        return g


# --------------------------------------------------------------------------------------------- statique
def _csv(nom):
    df = pd.read_csv(os.path.join(ROOT, "data", nom), dtype=str, keep_default_na=False)
    return df


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _bool(x):
    return {"true": True, "false": False}.get(str(x).strip().lower())


def _props(row, skip=()):
    out = {}
    for k, v in row.items():
        if k in skip or v == "":
            continue
        b, f = _bool(v), _num(v)
        out[k] = b if b is not None else (int(f) if f is not None and f.is_integer() and "." not in v else (f if f is not None else v))
    return out


@lru_cache(maxsize=1)
def graphe_statique():
    g = Graphe()
    for _, r in _csv("companies.csv").iterrows():
        g.node("Company", r.company_id, _props(r))
    for _, r in _csv("fuels.csv").iterrows():
        g.node("Fuel", r.fuel_id, _props(r))
    ports = _csv("ports.csv")
    for _, r in ports.iterrows():
        p = g.node("Port", r.port_id, _props(r))
        g.edge(p, "IN_BASIN", g.node("Basin", r.basin, dict(name=r.basin)))
    ships = _csv("ships.csv")
    for _, r in ships.iterrows():
        s = g.node("Ship", r.ship_id, _props(r, skip=("fuels_allowed",)))
        g.edge(f"Company:{r.company_id}", "OPERATES", s)
        g.edge(s, "HOMEPORT", f"Port:{r.homeport_id}")
        g.edge(s, "DEPLOYED_IN", g.node("Basin", r.basin, dict(name=r.basin)))
        for fid in r.fuels_allowed.split("|"):
            if f"Fuel:{fid}" in g.nodes:
                g.edge(s, "CAN_BURN", f"Fuel:{fid}", dict(main=(fid == r.main_fuel)))
    wz = _csv("weather_zones.csv")
    for _, r in wz.iterrows():
        g.node("WeatherZone", r.zone_id, _props(r))
    rz = _csv("regulatory_zones.csv")
    for _, r in rz.iterrows():
        g.node("RegulatoryZone", r.zone_id, _props(r))
    for _, r in _csv("regulations.csv").iterrows():
        g.node("Regulation", r.reg_id, _props(r))
    for _, r in _csv("regulation_targets.csv").iterrows():
        reg = f"Regulation:{r.reg_id}"
        if r.target_label == "RegulatoryZone":
            g.edge(f"RegulatoryZone:{r.target_id}", "SUBJECT_TO", reg)
        elif r.target_label == "Port":
            g.edge(f"Port:{r.target_id}", "SUBJECT_TO", reg)
        elif r.target_label == "PortGroup":
            for _, p in ports.iterrows():
                if _bool(p.eu_member) == (r.target_id == "EU_PORTS"):
                    g.edge(f"Port:{p.port_id}", "SUBJECT_TO", reg)
        elif r.target_label == "ShipGroup":
            for _, s in ships.iterrows():
                g.edge(reg, "APPLIES_TO", f"Ship:{s.ship_id}")
    # 9a-9b : port dans une zone (rectangle)
    for _, p in ports.iterrows():
        la, lo = float(p.lat), float(p.lon)
        for _, w in wz.iterrows():
            if float(w.lat_min) <= la <= float(w.lat_max) and float(w.lon_min) <= lo <= float(w.lon_max):
                g.edge(f"Port:{p.port_id}", "IN_WEATHER_ZONE", f"WeatherZone:{w.zone_id}")
        for _, z in rz.iterrows():
            if z.lat_min != "" and float(z.lat_min) <= la <= float(z.lat_max) and float(z.lon_min) <= lo <= float(z.lon_max):
                g.edge(f"Port:{p.port_id}", "IN_REG_ZONE", f"RegulatoryZone:{z.zone_id}")
    # 9c : compatibilité navire-port
    for _, s in ships.iterrows():
        for _, p in ports.iterrows():
            gt, pax, dr, loa = _num(s["gt"]), _num(s.pax_max), _num(s.draft_m), _num(s.loa_m)
            allowed = (_num(p.max_gt) is None or gt <= _num(p.max_gt)) and \
                      (_num(p.max_pax_per_ship) is None or pax <= _num(p.max_pax_per_ship))
            by_tender = _bool(p.tender_only) is True
            fits = _num(p.max_draft_m) is not None and dr <= _num(p.max_draft_m) and \
                _num(p.max_loa_m) is not None and loa <= _num(p.max_loa_m)
            tender_ok = (_num(p.tender_capacity_pax_h) or 0) > 0
            by_berth = allowed and fits
            if allowed and (by_tender or by_berth or tender_ok):
                g.edge(f"Ship:{s.ship_id}", "COMPATIBLE_WITH", f"Port:{p.port_id}",
                       dict(mode="quai" if by_berth else "mouillage",
                            shore_power_possible=bool(by_berth and _bool(s.shore_power) and (_num(p.shore_power_connectors) or 0) > 0)))
    # 9d : capacités
    caps = [("berth", "cruise_berths", "postes à quai pour paquebots", "postes"),
            ("ships_per_day", "max_ships_per_day", "navires de croisière par jour", "navires/jour"),
            ("pax_per_day", "max_pax_per_day", "passagers débarqués par jour", "passagers/jour"),
            ("megaships_per_day", "max_megaships_per_day", "mégapaquebots par jour", "navires/jour"),
            ("shore_power", "shore_power_connectors", "prises électriques à quai", "prises"),
            ("tender_pax_h", "tender_capacity_pax_h", "débit des chaloupes", "passagers/heure")]
    for _, p in ports.iterrows():
        for kind, col, lab, unit in caps:
            v = _num(p[col])
            if v is not None and v > 0:
                k = g.node("Capacity", f"{p.port_id}_{kind}",
                           dict(id=f"{p.port_id}_{kind}", kind=kind, limit=int(v), label=lab, unit=unit, port_id=p.port_id))
                g.edge(f"Port:{p.port_id}", "HAS_CAPACITY", k)
    return g


# --------------------------------------------------------------------------------------------- writeback
_VAL = r"'(?:[^'\\]|\\.)*'|true|false|null|-?[0-9][0-9.eE+-]*"
_KV = re.compile(rf"(\w+)\s*:\s*({_VAL})")
_NODE = re.compile(r"\((\w+):(\w+)\s*\{([^}]*)\}\)")
_REL = re.compile(r"\((\w+)\)-\[(\w*):(\w+)(?:\s*\{([^}]*)\})?\]->\((\w+)\)")
_SETMAP = re.compile(r"SET\s+(\w+)\s*\+=\s*\{([^}]*)\}")
_SETONE = re.compile(rf"SET\s+(\w+)\.(\w+)\s*=\s*({_VAL})")
_KEYS = dict(Scenario="id", Itinerary="id", Leg="id", Ship="ship_id", Port="port_id", Capacity="id",
             WeatherZone="zone_id", RegulatoryZone="zone_id")


def _val(t):
    if t.startswith("'"):
        return t[1:-1].replace("\\'", "'").replace("\\\\", "\\")
    if t in ("true", "false"):
        return t == "true"
    if t == "null":
        return None
    f = float(t)
    return int(f) if re.fullmatch(r"-?\d+", t) else f


def _map(s):
    return {k: _val(v) for k, v in _KV.findall(s or "")}


def rejouer_writeback(g, path):
    """Applique à g les MATCH/MERGE/SET d'un writeback.cypher (format produit par fc/export.py)."""
    text = open(path, encoding="utf-8").read()
    for stmt in re.split(r";\s*\n", text):
        if not stmt.strip():
            continue
        var = {}
        for v, label, body in _NODE.findall(stmt):
            m = _map(body)
            key = m[_KEYS[label]] if label in _KEYS else "|".join(f"{k}={m[k]}" for k in sorted(m))
            var[v] = g.node(label, key, m)
        for a, rv, typ, body, b in _REL.findall(stmt):
            m = _map(body)
            e = g.edge(var[a], typ, var[b], m, key="|".join(f"{k}={m[k]}" for k in sorted(m)))
            if rv:
                var[rv] = e
        for v, body in _SETMAP.findall(stmt):
            tgt = var.get(v)
            (g.nodes[tgt]["props"] if isinstance(tgt, str) else tgt).update(_map(body))
        for v, k, t in _SETONE.findall(stmt):
            tgt = var.get(v)
            (g.nodes[tgt]["props"] if isinstance(tgt, str) else tgt)[k] = _val(t)
    return g


@lru_cache(maxsize=16)
def _graphe_scenario(results_dir, scenario, mtime):
    g = graphe_statique().copy()
    rejouer_writeback(g, os.path.join(results_dir, scenario, "writeback.cypher"))
    return g


def graphe_scenario(results_dir, scenario):
    """Graphe statique + plan optimal du scénario (ce que contient Neo4j après load + writeback de ce scénario)."""
    p = os.path.join(results_dir, scenario or "", "writeback.cypher")
    if not scenario or not os.path.exists(p):
        return graphe_statique()
    return _graphe_scenario(results_dir, scenario, os.path.getmtime(p))


# --------------------------------------------------------------------------------------------- vues
def nom(g, nid):
    n = g.nodes[nid]
    p, lab = n["props"], n["label"]
    if lab == "Itinerary":
        return f"Itinéraire {p.get('ship_id', '')}"
    if lab == "Leg":
        return f"{p.get('from_port', '?')} → {p.get('to_port', '?')}"
    if lab == "Capacity":
        return f"{p.get('port_id')} · {p.get('kind')} ≤ {p.get('limit')}"
    if lab == "Slot":
        h = p.get("hour", -1)
        return f"{p.get('port_id')} J{p.get('day')}" + (f" {h}h" if h not in (-1, None) else "") + f" · {p.get('kind')}"
    if lab == "Scenario":
        return f"Scénario {p.get('id')}"
    if lab == "Regulation":
        return p.get("reg_id", nid)
    return str(p.get("name") or nid.split(":", 1)[1])


def sous_graphe(g, node_ids, edge_filter=None):
    """Nœuds donnés + toutes les relations entre eux (comme l'option « connect result nodes » de Neo4j Browser)."""
    ids = set(node_ids)
    edges = [(k, v) for k, v in g.edges.items() if k[0] in ids and k[2] in ids and (edge_filter is None or edge_filter(k))]
    return ids, edges


def voisins(g, nid, types=None):
    out = set()
    for (a, t, b, _k) in g.edges:
        if types and t not in types:
            continue
        if a == nid:
            out.add(b)
        elif b == nid:
            out.add(a)
    return out


def schema(g):
    """Méta-graphe : un nœud par étiquette, une relation par (étiquette, type, étiquette) — db.schema.visualization()."""
    from collections import Counter
    nc = Counter(n["label"] for n in g.nodes.values())
    ec = Counter((g.nodes[a]["label"], t, g.nodes[b]["label"]) for (a, t, b, _k) in g.edges)
    return nc, ec


def comptes(g):
    from collections import Counter
    return Counter(n["label"] for n in g.nodes.values()), Counter(k[1] for k in g.edges)


if __name__ == "__main__":
    import sys
    res = os.path.join(ROOT, "results")
    g = graphe_statique().copy()
    import glob
    for f in sorted(glob.glob(os.path.join(res, "*", "writeback.cypher"))) if "--tous" in sys.argv else []:
        rejouer_writeback(g, f)
    nc, ec = comptes(g)
    print("Nœuds :", ", ".join(f"{k} {v}" for k, v in sorted(nc.items())))
    print("Relations :", ", ".join(f"{k} {v}" for k, v in sorted(ec.items())))
