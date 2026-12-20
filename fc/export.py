"""Sorties : CSV, JSON, carte PNG et script Cypher pour réécrire le plan dans Neo4j (section 8.2)."""
import json
import os
import numpy as np
import pandas as pd


def itineraries_df(chosen):
    rows = []
    for s, c in chosen.items():
        for k, x in enumerate(c.calls, 1):
            rows.append(dict(ship=s, ordre=k, port=x.port, jour=x.day, arrivee_h=x.arr, depart_h=x.dep,
                             mode=x.mode, prise_quai=x.ops, satisfaction=round(x.sat),
                             cout_eur=round(x.cost)))
    return pd.DataFrame(rows)


def legs_df(chosen, routes=None):
    rows = []
    for s, c in chosen.items():
        for l in c.legs:
            vp = getattr(l, "vprof", None)
            rows.append(dict(ship=s, de=l.i, vers=l.j, jour_dep=l.d0, h_dep=l.h0, jour_arr=l.d1, h_arr=l.h1,
                             route=route_name(routes, l) if routes is not None else l.route,
                             vitesse_kn=round(l.v, 1),
                             vitesse_min_kn=round(float(vp.min()) if vp is not None else l.v, 1),
                             vitesse_max_kn=round(float(vp.max()) if vp is not None else l.v, 1),
                             p_depassement_securite=round(getattr(l, "p_unsafe", 0.0), 3),
                             distance_nm=round(l.dist),
                             carburant_t=round(l.fuel_t, 1), co2_t=round(l.co2, 1), ets_eur=round(l.ets),
                             malades=round(l.sick, 1), hs_max_m=round(l.max_hs, 2)))
    return pd.DataFrame(rows)


def congestion_df(lp, cfg):
    rows = []
    for key, d in lp.duals.items():
        if abs(d) < 1e-6:
            continue
        kind, p, t = key
        closed = abs(d) >= 0.5 * cfg.big_m
        rows.append(dict(ressource=kind, port=p,
                         jour=t // 24 if kind in ("berth", "ops") else t,
                         heure=t % 24 if kind in ("berth", "ops") else None,
                         prix_congestion_eur=None if closed else round(-d, 2),
                         sature_par_trafic_de_fond=closed))
    cols = ["ressource", "port", "jour", "heure", "prix_congestion_eur", "sature_par_trafic_de_fond"]
    return pd.DataFrame(rows).sort_values(["port", "ressource", "jour"]) if rows else pd.DataFrame(columns=cols)


ROUTE_NAMES = {0: "la plus courte", 1: "évite la houle", 2: "variante"}


def route_name(routes, l):
    """Nom lisible de la route d'un trajet (type enregistré par fc/legs.py, sinon par index)."""
    R = routes[(l.i, l.j)][l.route]
    return R.get("kind") or ROUTE_NAMES.get(l.route, f"route {l.route + 1}")
SLOT_TO_CAPACITY = {"berth": "berth", "ships": "ships_per_day", "pax": "pax_per_day",
                    "mega": "megaships_per_day", "ops": "shore_power"}


def load_zones(data_dir):
    """Zones météo et réglementaires (rectangles ou cercles) pour calculer les zones traversées."""
    zones = []
    for fname, label in (("weather_zones.csv", "WeatherZone"), ("regulatory_zones.csv", "RegulatoryZone")):
        f = os.path.join(data_dir, fname)
        if not os.path.exists(f):
            continue
        for _, z in pd.read_csv(f).iterrows():
            if pd.notna(z.get("lat_min")):
                zones.append(dict(label=label, id=z["zone_id"], kind="rect", box=(z["lat_min"], z["lat_max"],
                                                                                    z["lon_min"], z["lon_max"])))
            elif pd.notna(z.get("center_lat")) and pd.notna(z.get("radius_nm")):
                zones.append(dict(label=label, id=z["zone_id"], kind="circle",
                                  c=(z["center_lat"], z["center_lon"]), r=float(z["radius_nm"])))
    return zones


def _inside(z, lat, lon):
    if z["kind"] == "rect":
        a, b, c, d = z["box"]
        return (lat >= a) & (lat <= b) & (lon >= c) & (lon <= d)
    la, lo = z["c"]
    dy = (lat - la) * 60.0
    dx = (lon - lo) * 60.0 * np.cos(np.radians(la))
    return np.hypot(dx, dy) <= z["r"]


def leg_records(chosen, routes, grid, zones, eu=None):
    """Une ligne par trajet du plan : propriétés + zones traversées (distance parcourue dans chaque zone)."""
    out = {}
    for s, c in chosen.items():
        recs = []
        for k, l in enumerate(c.legs, 1):
            R = routes[(l.i, l.j)][l.route]
            cells = np.asarray(R["cells"])
            lat, lon = grid.cell_lat[cells], grid.cell_lon[cells]
            seg = np.concatenate([[0.0], np.asarray(R["dist"], dtype=float)])[: len(cells)]
            crosses = []
            for z in zones:
                m = _inside(z, lat, lon)
                if m.any():
                    crosses.append((z["label"], z["id"], round(float(seg[m].sum()), 1)))
            cov = None
            if eu is not None:
                a, b = bool(eu.get(l.i, False)), bool(eu.get(l.j, False))
                cov = 1.0 if (a and b) else (0.5 if (a or b) else 0.0)
            props = dict(order=k, from_port=l.i, to_port=l.j, day_dep=l.d0, hour_dep=l.h0, day_arr=l.d1, hour_arr=l.h1,
                         route=route_name(routes, l), speed_kn=round(l.v, 1),
                         distance_nm=round(l.dist), fuel_t=round(l.fuel_t, 1), co2_t=round(l.co2, 1),
                         ets_eur=round(l.ets), sick=round(l.sick, 1), hs_max_m=round(l.max_hs, 2))
            if cov is not None:
                props["ets_coverage"] = cov
            recs.append((props, crosses))
        out[s] = recs
    return out


def cypher_writeback(scenario_id, chosen, cong, kpi, legs=None):
    q = [f"MERGE (sc:Scenario {{id: '{scenario_id}'}}) SET sc += {_props(kpi)};"]
    for s, c in chosen.items():
        it = f"{scenario_id}_{s}"
        q.append(f"MATCH (sc:Scenario {{id: '{scenario_id}'}}), (s:Ship {{ship_id: '{s}'}}) "
                 f"MERGE (it:Itinerary {{id: '{it}'}}) SET it += {_props(dict(ship_id=s, cost=round(c.cost), co2=round(c.co2, 1), sick=round(c.sick, 1), satisfaction=round(c.sat)))} "
                 f"MERGE (sc)-[:CONTAINS]->(it) MERGE (it)-[:FOR_SHIP]->(s);")
        for x in c.calls:
            q.append(f"MATCH (it:Itinerary {{id: '{it}'}}), (p:Port {{port_id: '{x.port}'}}) "
                     f"MERGE (it)-[r:CALLS_AT {{day: {x.day}}}]->(p) SET r += {_props(dict(arrival=x.arr, departure=x.dep, mode=x.mode, shore_power=x.ops))};")
        for props, crosses in (legs or {}).get(s, []):
            lid = f"{it}_L{props['order']}"
            q.append(f"MATCH (it:Itinerary {{id: '{it}'}}), (a:Port {{port_id: '{props['from_port']}'}}), "
                     f"(b:Port {{port_id: '{props['to_port']}'}}) "
                     f"MERGE (lg:Leg {{id: '{lid}'}}) SET lg += {_props(dict(props, scenario=scenario_id, ship_id=s))} "
                     f"MERGE (it)-[:HAS_LEG {{order: {props['order']}}}]->(lg) "
                     f"MERGE (lg)-[:DEPARTS_FROM]->(a) MERGE (lg)-[:ARRIVES_AT]->(b);")
            for label, zid, nm in crosses:
                q.append(f"MATCH (lg:Leg {{id: '{lid}'}}), (z:{label} {{zone_id: '{zid}'}}) "
                         f"MERGE (lg)-[r:CROSSES]->(z) SET r.distance_nm = {nm};")
    if len(cong):
        for _, r in cong.iterrows():
            if r["prix_congestion_eur"] is None or pd.isna(r["prix_congestion_eur"]):
                continue
            h = -1 if r["heure"] is None or pd.isna(r["heure"]) else int(r["heure"])
            q.append(f"MATCH (p:Port {{port_id: '{r['port']}'}}) "
                     f"MERGE (sl:Slot {{scenario: '{scenario_id}', kind: '{r['ressource']}', port_id: '{r['port']}', day: {int(r['jour'])}, hour: {h}}}) "
                     f"SET sl.congestion_price = {float(r['prix_congestion_eur'])} MERGE (sl)-[:AT]->(p);")
            kind = SLOT_TO_CAPACITY.get(r["ressource"])
            if kind:
                q.append(f"MATCH (sl:Slot {{scenario: '{scenario_id}', kind: '{r['ressource']}', port_id: '{r['port']}', "
                         f"day: {int(r['jour'])}, hour: {h}}}), (k:Capacity {{id: '{r['port']}_{kind}'}}) "
                         f"MERGE (sl)-[:SATURATES]->(k);")
    return "\n".join(q) + "\n"


def _props(d):
    def v(x):
        if isinstance(x, bool):
            return "true" if x else "false"
        if isinstance(x, (int, float, np.floating, np.integer)):
            return repr(float(x)) if isinstance(x, (float, np.floating)) else str(int(x))
        return "'" + str(x).replace("'", "\\'") + "'"
    return "{" + ", ".join(f"{k}: {v(x)}" for k, x in d.items()) + "}"


def draw_map(path, grid, data, chosen, routes, waves=None, t_hs=None, title=""):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(13, 6.2), dpi=130)
    ext = [grid.lons[0], grid.lons[-1], grid.lats[0], grid.lats[-1]]
    if waves is not None and t_hs is not None:
        LON, LAT = np.meshgrid(grid.lons[::3], grid.lats[::3])
        hs = waves.hs(LAT, LON, t_hs)
        hs = np.where(grid.sea[::3, ::3], hs, np.nan)
        im = ax.imshow(hs, origin="lower", extent=ext, cmap="Blues", vmin=0, vmax=6, aspect="auto", alpha=0.85)
        fig.colorbar(im, ax=ax, label=f"Hs (m) à t = {t_hs} h", shrink=0.8)
    land = np.where(grid.sea, np.nan, 1.0)
    ax.imshow(land, origin="lower", extent=ext, cmap="Greys", vmin=0, vmax=3, aspect="auto")
    colors = plt.cm.tab10(np.arange(10))
    for k, (s, c) in enumerate(chosen.items()):
        for l in c.legs:
            R = routes[(l.i, l.j)][l.route]
            la = grid.cell_lat[R["cells"]]
            lo = grid.cell_lon[R["cells"]]
            ax.plot(lo, la, color=colors[k % 10], lw=1.6, alpha=0.9, label=s if l is c.legs[0] else None)
    for p, r in data.ports.iterrows():
        ax.plot(r["lon"], r["lat"], "o", ms=3.5, color="black")
        ax.annotate(p, (r["lon"], r["lat"]), fontsize=7, xytext=(3, 3), textcoords="offset points")
    ax.set_xlim(ext[0], ext[1]); ax.set_ylim(ext[2], ext[3])
    ax.set_title(title); ax.legend(loc="lower left", fontsize=8, ncol=4)
    fig.tight_layout(); fig.savefig(path); plt.close(fig)


def geometry(chosen, routes, grid, step=3):
    """Tracé de chaque trajet (points lat/lon et heure de passage), pour la carte animée."""
    out = {}
    for s, c in chosen.items():
        legs = []
        for l in c.legs:
            R = routes[(l.i, l.j)][l.route]
            cells = R["cells"]
            v = l.speeds(len(R["dist"])) if hasattr(l, "speeds") else np.full(len(R["dist"]), l.v)
            t = 24 * l.d0 + l.h0 + np.concatenate([[0.0], np.cumsum(R["dist"] / v)])
            idx = list(range(0, len(cells), step))
            if idx[-1] != len(cells) - 1:
                idx.append(len(cells) - 1)
            legs.append(dict(de=l.i, vers=l.j, t_dep=24 * l.d0 + l.h0, t_arr=24 * l.d1 + l.h1,
                             v=round(l.v, 2), route=l.route, kind=route_name(routes, l),
                             jour=l.d0,
                             lat=[round(float(grid.cell_lat[cells[k]]), 3) for k in idx],
                             lon=[round(float(grid.cell_lon[cells[k]]), 3) for k in idx],
                             t=[round(float(t[k]), 2) for k in idx]))
        out[s] = legs
    return out


def capacities_df(cap, ports, days):
    rows = []
    for p in ports.index:
        for d in range(days + 1):
            row = dict(port=p, jour=d, quais_total=cap[("berth", p)],
                       quais_libres=cap(("berth", p, 24 * d)),
                       occupation_fond=round(cap.occupancy(p, d), 3))
            for kind, col in (("ships", "quota_navires_libre"), ("pax", "quota_pax_libre"),
                              ("mega", "quota_mega_libre"), ("ops", "prises_libres")):
                if (kind, p) in cap:
                    row[col] = cap((kind, p, 24 * d if kind == "ops" else d))
            rows.append(row)
    return pd.DataFrame(rows)


def save_all(outdir, scenario_id, res, chosen, cfg, kpi, extra, grid, data, routes, waves, t_hs=None,
             cap=None, weather_name=None):
    os.makedirs(outdir, exist_ok=True)
    with open(os.path.join(outdir, "geometrie.json"), "w") as f:
        json.dump(geometry(chosen, routes, grid), f)
    if cap is not None:
        capacities_df(cap, data.ports, cfg.horizon_days).to_csv(os.path.join(outdir, "capacites.csv"), index=False)
    extra = dict(extra, meteo=weather_name)
    itineraries_df(chosen).to_csv(os.path.join(outdir, "itineraires.csv"), index=False)
    legs_df(chosen, routes).to_csv(os.path.join(outdir, "trajets.csv"), index=False)
    cong = congestion_df(res.lp, cfg)
    cong.to_csv(os.path.join(outdir, "prix_congestion.csv"), index=False)
    pd.DataFrame(res.history).to_csv(os.path.join(outdir, "convergence.csv"), index=False)
    with open(os.path.join(outdir, "resultats.json"), "w", encoding="utf-8") as f:
        json.dump(dict(scenario=scenario_id, kpi=kpi, **extra), f, indent=2, ensure_ascii=False, default=float)
    with open(os.path.join(outdir, "writeback.cypher"), "w", encoding="utf-8") as f:
        zones = load_zones(getattr(cfg, "data_dir", "data"))
        legs = leg_records(chosen, routes, grid, zones, data.ports["eu_member"].to_dict())
        f.write(cypher_writeback(scenario_id, chosen, cong, {k: round(v, 1) for k, v in kpi.items()}, legs))
    try:
        import matplotlib  # noqa: F401  (image statique facultative : absente des déploiements allégés)
        draw_map(os.path.join(outdir, "carte.png"), grid, data, chosen, routes, waves, t_hs,
                 title=f"Plan de flotte - scénario {scenario_id}")
    except ImportError:
        pass
    return cong
