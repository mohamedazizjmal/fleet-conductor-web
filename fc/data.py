"""Chargement des données : CSV (par défaut) ou Neo4j (si un serveur est disponible).

Les deux chemins renvoient les mêmes DataFrames, pour que le reste du code
ne dépende pas de la source.
"""
from dataclasses import dataclass
import os
import numpy as np
import pandas as pd


@dataclass
class Data:
    ships: pd.DataFrame
    ports: pd.DataFrame
    fuels: pd.DataFrame
    compat: dict            # (ship_id, port_id) -> "quai" | "mouillage"


def _compat(ships: pd.DataFrame, ports: pd.DataFrame) -> dict:
    """Même règle que la relation COMPATIBLE_WITH de import.cypher (section 9c)."""
    out = {}
    for _, s in ships.iterrows():
        for _, p in ports.iterrows():
            allowed = (pd.isna(p["max_gt"]) or s["gt"] <= p["max_gt"]) and \
                      (pd.isna(p["max_pax_per_ship"]) or s["pax_max"] <= p["max_pax_per_ship"])
            if not allowed:
                continue
            fits = (not pd.isna(p["max_draft_m"])) and s["draft_m"] <= p["max_draft_m"] and \
                   (not pd.isna(p["max_loa_m"])) and s["loa_m"] <= p["max_loa_m"]
            tender = bool(p.tender_only) or (not pd.isna(p.tender_capacity_pax_h) and p.tender_capacity_pax_h > 0)
            if fits:
                out[(s.ship_id, p.port_id)] = "quai"
            elif tender:
                out[(s.ship_id, p.port_id)] = "mouillage"
    return out


def calibrate_attractiveness(pax, lo=3.0, hi=10.0):
    """Attractivité calibrée sur la fréquentation réelle : échelle logarithmique des passagers de croisière
    annuels, ramenée entre lo (port le moins fréquenté) et hi (le plus fréquenté)."""
    x = np.log(pd.to_numeric(pax, errors="coerce").astype(float))
    return (lo + (hi - lo) * (x - x.min()) / (x.max() - x.min())).round(1)


def select_ports(ports: pd.DataFrame, etendu=False, attractivite="experte") -> pd.DataFrame:
    ports = ports.copy()
    if "passagers_croisiere_an" in ports and ports["passagers_croisiere_an"].notna().all():
        ports["attractiveness_experte"] = ports["attractiveness"]
        ports["attractiveness_calibree"] = calibrate_attractiveness(ports["passagers_croisiere_an"])
        if attractivite == "calibree":
            ports["attractiveness"] = ports["attractiveness_calibree"]
    if "jeu" in ports and not etendu:
        ports = ports[ports["jeu"].fillna("base") == "base"]
    return ports


def load_csv(data_dir: str, etendu=False, attractivite="experte") -> Data:
    ships = pd.read_csv(os.path.join(data_dir, "ships.csv"))
    ports = select_ports(pd.read_csv(os.path.join(data_dir, "ports.csv")), etendu, attractivite)
    fuels = pd.read_csv(os.path.join(data_dir, "fuels.csv")).set_index("fuel_id")
    for col in ["eu_member", "tender_only", "is_homeport", "lng_bunkering"]:
        ports[col] = ports[col].astype(str).str.lower() == "true"
    for col in ["scrubber", "shore_power"]:
        ships[col] = ships[col].astype(str).str.lower() == "true"
    ships["k_prop"] = ships.prop_motor_power_mw / ships.speed_max_kn ** 3
    return Data(ships=ships.set_index("ship_id", drop=False),
                ports=ports.set_index("port_id", drop=False),
                fuels=fuels, compat=_compat(ships, ports))


def load_neo4j(uri: str, user: str, password: str, etendu=False, attractivite="experte") -> Data:
    """Lit le graphe construit par data/import.cypher (non testé ici : pas de serveur Neo4j)."""
    from neo4j import GraphDatabase
    drv = GraphDatabase.driver(uri, auth=(user, password))
    with drv.session() as s:
        ships = pd.DataFrame([dict(r["s"]) for r in s.run("MATCH (s:Ship) RETURN s")])
        ports = pd.DataFrame([dict(r["p"]) for r in s.run(
            "MATCH (p:Port)-[:IN_BASIN]->(b:Basin) RETURN p {.*, basin: b.name} AS p")])
        fuels = pd.DataFrame([dict(r["f"]) for r in s.run("MATCH (f:Fuel) RETURN f")])
        rows = s.run("MATCH (s:Ship)-[c:COMPATIBLE_WITH]->(p:Port) "
                     "RETURN s.ship_id AS s, p.port_id AS p, c.mode AS m")
        compat = {(r["s"], r["p"]): r["m"] for r in rows}
        main = {r["s"]: r["f"] for r in s.run(
            "MATCH (s:Ship)-[r:CAN_BURN {main: true}]->(f:Fuel) RETURN s.ship_id AS s, f.fuel_id AS f")}
        home = {r["s"]: r["p"] for r in s.run(
            "MATCH (s:Ship)-[:HOMEPORT]->(p:Port) RETURN s.ship_id AS s, p.port_id AS p")}
        comp = {r["s"]: r["c"] for r in s.run(
            "MATCH (c:Company)-[:OPERATES]->(s:Ship) RETURN s.ship_id AS s, c.company_id AS c")}
        fuels_ok = {}
        for r in s.run("MATCH (s:Ship)-[:CAN_BURN]->(f:Fuel) RETURN s.ship_id AS s, collect(f.fuel_id) AS f"):
            fuels_ok[r["s"]] = "|".join(sorted(r["f"]))
    drv.close()
    ships["main_fuel"] = ships.ship_id.map(main)
    ships["homeport_id"] = ships.ship_id.map(home)
    ships["company_id"] = ships.ship_id.map(comp)
    ships["fuels_allowed"] = ships.ship_id.map(fuels_ok)
    # colonnes facultatives absentes du graphe si aucune valeur n'existe
    for col in ["max_gt", "max_pax_per_ship", "max_ships_per_day", "max_megaships_per_day", "max_pax_per_day",
                "tender_capacity_pax_h", "max_loa_m", "max_draft_m"]:
        if col not in ports:
            ports[col] = float("nan")
    for col in ["eu_member", "tender_only", "is_homeport", "lng_bunkering"]:
        ports[col] = ports[col].fillna(False).astype(bool)
    ports["lat"] = ports["lat"].astype(float)
    ports["lon"] = ports["lon"].astype(float)
    ports = select_ports(ports, etendu, attractivite)
    compat = {k: v for k, v in compat.items() if k[1] in set(ports.port_id)}
    fuels = fuels.rename(columns={"cf_co2": "cf_co2_t_per_t", "lcv_mj_kg": "lcv_mj_per_kg",
                                  "wtw_gco2e_mj": "wtw_ghg_gco2e_per_mj",
                                  "price_usd_t": "price_usd_per_t"}).set_index("fuel_id")
    return Data(ships=ships.set_index("ship_id", drop=False),
                ports=ports.set_index("port_id", drop=False), fuels=fuels, compat=compat)
