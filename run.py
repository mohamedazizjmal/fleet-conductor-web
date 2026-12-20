"""Fleet Conductor - prototype de bout en bout.

    python run.py                  # scénarios calme + mistral + fermeture d'un port
    python run.py --scenarios calme meltem
    python run.py --no-background  # sans trafic des autres compagnies

Les sorties vont dans results/<scénario>/ ; une synthèse dans results/synthese.md.
"""
import argparse
import json
import os
import pickle
import time

from fc.config import Config
from fc.data import load_csv
from fc.grid import SeaGrid
from fc.real_weather import load_waves
from fc.physics import ShipModel
from fc.legs import build_routes, build_leg_options
from fc.columns import capacities, build_call_options
from fc.cg import column_generation
from fc.extensions import kpis, first_come, naive_baseline, evaluate_under, restrict_for_replan
from fc.export import save_all

STORM_PEAK_H = {"calme": 96, "mistral": 42, "meltem": 96, "haute_saison": 96}
# scénario -> (météo, facteur d'occupation des ports par les autres compagnies)
SCENARIOS = {"calme": ("calme", 1.0), "mistral": ("mistral", 1.0), "meltem": ("meltem", 1.0),
             "haute_saison": ("calme", 1.4)}


def prepare(cfg, data, grid, ships, name, cache_dir, start=None):
    """name = scénario synthétique ou chemin d'un fichier météo réel (.nc Copernicus, .npz Open-Meteo)."""
    tag = os.path.splitext(os.path.basename(name))[0]
    path = os.path.join(cache_dir, f"cache_{tag}{'_' + start if start else ''}{'_etendu' if cfg.ports_etendus else ''}"
                                   f"{cfg.tag_navigation()}.pkl")
    waves = load_waves(name, start)
    if os.path.exists(path):
        routes, legs = pickle.load(open(path, "rb"))
    elif os.path.exists(path + ".gz"):                   # cache compressé (déploiement en ligne)
        import gzip
        with gzip.open(path + ".gz", "rb") as f:
            routes, legs = pickle.load(f)
    else:
        routes, _ = build_routes(grid, data, waves, cfg, 24 * cfg.horizon_days)
        legs, _ = build_leg_options(ships, data, routes, waves, cfg)
        pickle.dump((routes, legs), open(path, "wb"))
    return waves, routes, legs


def run_one(name, cfg, data, grid, ships, out_root, log, background=True, start=None):
    weather, scale = SCENARIOS[name]
    log(f"\n=== Scénario {name} (météo {weather}, occupation des ports x{scale}) ===")
    t0 = time.time()
    cap = capacities(data.ports, background=background, scale=scale)
    calls = {s: build_call_options(m, data, cfg, cap) for s, m in ships.items()}
    waves, routes, legs = prepare(cfg, data, grid, ships, weather, out_root, start)
    if hasattr(waves, "describe"):
        log("  météo réelle : " + waves.describe())
    log(f"  trajets prêts ({sum(len(v) for s in legs for v in legs[s].values())} options, {time.time() - t0:.0f} s)")
    res = column_generation(ships, legs, calls, cfg, cap, list_bits(data), log=log)
    chosen = res.chosen
    central = kpis(list(chosen.values()), cfg)
    fc_cols, failed = first_come(ships, legs, calls, cfg, cap, list_bits(data))
    fc = kpis(list(fc_cols.values()), cfg)
    naive = {s: naive_baseline(c, ships[s], routes, waves, data, cfg) for s, c in chosen.items()}
    naive_tot = {k: sum(v[k] for v in naive.values()) for k in ("cost", "co2", "fuel_t", "sick", "J")}
    coord = {s: round(chosen[s].J - res.solo[s].J) for s in chosen}
    extra = dict(
        lp=res.lp.obj, mip=res.mip.obj, borne_inf=res.lb, ecart=res.gap, iterations=len(res.history),
        colonnes=len(res.columns), secondes=round(res.seconds, 1), deficit_fueleu_g=res.mip.z_fe,
        ecarts_capacite=res.mip.slack,
        premier_arrive=dict(kpi=fc, navires_sans_solution=failed,
                            itineraires={s: c.describe() for s, c in fc_cols.items()}),
        reference_naive=naive_tot, cout_coordination=coord,
        itineraires={s: c.describe() for s, c in chosen.items()})
    extra["premier_arrive"]["geometrie"] = None
    extra["solo"] = {s: dict(J=c.J, cost=c.cost, co2=c.co2, sick=c.sick, sat=c.sat, itineraire=c.describe())
                     for s, c in res.solo.items()}
    extra["chosen_J"] = {s: dict(J=c.J, cost=c.cost, co2=c.co2, sick=c.sick, sat=c.sat, fuel_t=c.fuel_t,
                                 ets=c.ets, cb=c.cb, fees=c.fees) for s, c in chosen.items()}
    extra["meteo_debut"] = start
    peak = getattr(waves, "t_peak", None) or STORM_PEAK_H.get(name, 96)
    cong = save_all(os.path.join(out_root, name), name, res, chosen, cfg, central, extra, grid, data,
                    routes, waves, peak, cap=cap, weather_name=weather)
    log(f"  plan central : F = {central['F']:,.0f} €, coût {central['cost']:,.0f} €, CO2 {central['co2']:,.0f} t, "
        f"malades {central['sick']:.0f}, {central['calls']} escales")
    log(f"  premier arrivé : F = {fc['F']:,.0f} € ({len(failed)} navire(s) sans solution)")
    return dict(name=name, res=res, chosen=chosen, central=central, fc=fc, failed=failed, naive=naive_tot,
                coord=coord, routes=routes, waves=waves, legs=legs, cong=cong, cap=cap, calls=calls)


# Semaine réelle du 6 au 12 octobre 2025 (data/itineraires_reels_2025-10-06.csv) : seuls les 5 navires présents
# en Méditerranée, chacun part du port où il se trouvait le 6 octobre et finit là où il était le 13
# (ou au dernier port couvert par le modèle). Ports étendus (34) et attractivité calibrée sur la fréquentation.
SEMAINE_REELLE = dict(
    navires=["S1", "S2", "S3", "S4", "S8"],
    depart={"S1": "NAP", "S2": "BCN", "S3": "PMO", "S4": "AGP", "S8": "VFR"},
    arrivee={"S1": "NAP", "S2": "CAG", "S3": "PMO", "S4": "TNG", "S8": "CTA"})


def list_bits(data):
    return {p: 1 << i for i, p in enumerate(data.ports.index)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenarios", nargs="+", default=["calme", "mistral", "haute_saison"])
    ap.add_argument("--no-background", action="store_true")
    ap.add_argument("--close-day", type=int, default=3)
    ap.add_argument("--kappa", type=float, default=50000.0, help="coût d'une escale annulée (€)")
    ap.add_argument("--out", default="results")
    ap.add_argument("--weather-file", default=None,
                    help="météo réelle : .nc (tools/download_copernicus.py) ou .npz (tools/download_openmeteo.py)")
    ap.add_argument("--start", default=None, help="date du jour 0 de la croisière (AAAA-MM-JJ), météo réelle")
    ap.add_argument("--season-scale", type=float, default=1.0, help="occupation des ports pour la météo réelle")
    ap.add_argument("--semaine-reelle", action="store_true",
                    help="semaine du 6 octobre 2025 : 5 navires réels, ports de départ réels, 34 ports, "
                         "attractivité calibrée (à combiner avec --weather-file pour la météo réelle)")
    ap.add_argument("--attractivite", choices=["calibree", "experte"], default="calibree",
                    help="avec --semaine-reelle : attractivité calibrée sur la fréquentation (défaut) ou notes d'expert")
    ap.add_argument("--modele-v1", action="store_true",
                    help="navigation v1 : 3 routes figées et vitesse constante par trajet (pour comparer)")
    ap.add_argument("--stochastique", action="store_true",
                    help="météo incertaine : coût espéré sur un ensemble de prévisions + sécurité probabiliste")
    ap.add_argument("--neo4j", nargs=3, metavar=("URI", "USER", "PASSWORD"),
                    help="lire navires, ports et compatibilités dans Neo4j au lieu des CSV")
    args = ap.parse_args()
    if args.semaine_reelle:
        name = "semaine_reelle" + ("" if args.attractivite == "calibree" else "_experte")
        SCENARIOS[name] = (args.weather_file or "calme", args.season_scale)
        args.scenarios = [name]
    elif args.weather_file:
        tag = "reel_" + os.path.splitext(os.path.basename(args.weather_file))[0]
        SCENARIOS[tag] = (args.weather_file, args.season_scale)
        if args.scenarios == ap.get_default("scenarios"):
            args.scenarios = [tag]
        else:
            args.scenarios.append(tag)

    os.makedirs(args.out, exist_ok=True)
    jname = "journal.txt" if args.scenarios == ap.get_default("scenarios") else f"journal_{'_'.join(args.scenarios)}.txt"
    logf = open(os.path.join(args.out, jname), "w", encoding="utf-8")

    def log(msg):
        print(msg, flush=True)
        logf.write(msg + "\n")

    cfg = Config()
    if args.modele_v1:
        cfg.routage_dynamique = cfg.vitesse_variable = False
    if args.stochastique:
        cfg.incertitude = True
    kw = {}
    if args.semaine_reelle:
        cfg.ship_ids = SEMAINE_REELLE["navires"]
        cfg.start_port_override = dict(SEMAINE_REELLE["depart"])
        cfg.end_port_override = dict(SEMAINE_REELLE["arrivee"])
        cfg.ports_etendus, cfg.attractivite = True, args.attractivite
        kw = dict(etendu=True, attractivite=args.attractivite)
    if args.neo4j:
        from fc.data import load_neo4j
        data = load_neo4j(*args.neo4j, **kw)
        log(f"Données lues dans Neo4j ({args.neo4j[0]}) : {len(data.ships)} navires, {len(data.ports)} ports, "
            f"{len(data.compat)} relations COMPATIBLE_WITH")
    else:
        data = load_csv(cfg.data_dir, **kw)
    grid = SeaGrid(cfg)
    ships = {s: ShipModel(data.ships.loc[s], data.fuels, cfg) for s in cfg.ship_ids}
    log(f"Grille : {grid.n} cellules de mer ; {len(ships)} navires ; {len(data.ports)} ports")
    for s, m in ships.items():
        log(f"  {s} {m.name:18s} carburant {m.fuel}, vitesse économique {m.v_eco():.1f} kn, "
            f"{sum(1 for (x, _) in data.compat if x == s)} ports compatibles")

    out = {name: run_one(name, cfg, data, grid, ships, args.out, log, not args.no_background, args.start)
           for name in args.scenarios}
    summary = {}
    for name, r in out.items():
        summary[name] = dict(central=r["central"], premier_arrive=r["fc"], naive=r["naive"],
                             ecart=r["res"].gap, iterations=len(r["res"].history), secondes=r["res"].seconds,
                             cout_coordination=r["coord"])

    # --- valeur de la replanification météo : plan "calme" exécuté sous mistral ---
    if "calme" in out and "mistral" in out:
        calm = out["calme"]
        ev = {s: evaluate_under(c, ships[s], calm["routes"], out["mistral"]["waves"], data, cfg)
              for s, c in calm["chosen"].items()}
        summary["plan_calme_sous_mistral"] = dict(
            cost=sum(v["cost"] for v in ev.values()), co2=sum(v["co2"] for v in ev.values()),
            sick=sum(v["sick"] for v in ev.values()),
            trajets_hors_seuil_securite=sum(v["unsafe_legs"] for v in ev.values()),
            detail={s: dict(unsafe=v["unsafe_legs"], max_hs=round(v["max_hs"], 2), sick=round(v["sick"], 1))
                    for s, v in ev.items()})
        log(f"\nPlan calme rejoué sous mistral : {summary['plan_calme_sous_mistral']['trajets_hors_seuil_securite']} "
            f"trajet(s) au-delà du seuil de sécurité, {summary['plan_calme_sous_mistral']['sick']:.0f} malades")

    # --- replanification après fermeture d'un port (scénario C) ---
    if "calme" in out:
        calm = out["calme"]
        day = args.close_day
        counts = {}
        for c in calm["chosen"].values():
            for x in c.calls:
                if x.day == day:
                    counts[x.port] = counts.get(x.port, 0) + 1
        port = max(counts, key=counts.get)
        log(f"\n=== Replanification : {port} fermé le jour {day} ({counts[port]} navire(s) concerné(s)) ===")
        L2, C2 = restrict_for_replan(ships, calm["legs"], calm["calls"], calm["chosen"], port, day, args.kappa)
        res2 = column_generation(ships, L2, C2, cfg, calm["cap"], list_bits(data), log=log)
        changed = {}
        for s in ships:
            a = {(x.port, x.day) for x in calm["chosen"][s].calls}
            b = {(x.port, x.day) for x in res2.chosen[s].calls}
            if a != b:
                changed[s] = dict(avant=calm["chosen"][s].describe(), apres=res2.chosen[s].describe())
        k2 = kpis(list(res2.chosen.values()), cfg)
        summary["replanification"] = dict(port_ferme=port, jour=day, navires_modifies=changed, kpi=k2,
                                          secondes=res2.seconds, ecart=res2.gap)
        save_all(os.path.join(args.out, f"fermeture_{port}_J{day}"), f"fermeture_{port}_J{day}", res2, res2.chosen,
                 cfg, k2, dict(port_ferme=port, jour=day, navires_modifies=changed,
                               chosen_J={s: dict(J=c.J, cost=c.cost, co2=c.co2, sick=c.sick, sat=c.sat,
                                                 fuel_t=c.fuel_t, ets=c.ets, cb=c.cb, fees=c.fees)
                                         for s, c in res2.chosen.items()},
                               itineraires={s: c.describe() for s, c in res2.chosen.items()}),
                 grid, data, calm["routes"], None, cap=calm["cap"], weather_name="calme")
        log(f"  {len(changed)} navire(s) modifié(s) en {res2.seconds:.0f} s, écart {res2.gap:.1e}")

    # on complète la synthèse existante au lieu de l'écraser (un scénario lancé seul ne doit pas
    # effacer les résultats des autres scénarios)
    syn_path = os.path.join(args.out, "synthese.json")
    merged = {}
    if os.path.exists(syn_path):
        try:
            merged = json.load(open(syn_path, encoding="utf-8"))
        except ValueError:
            merged = {}
    merged.update(summary)
    tmp = syn_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(merged, f, indent=2, ensure_ascii=False, default=float)
    os.replace(tmp, syn_path)
    log("\nTerminé.")


if __name__ == "__main__":
    main()
