"""Tableau de bord Fleet Conductor (Dash).

    python dashboard/app.py                     # lit results/ et data/*.csv
    python dashboard/app.py --neo4j bolt://localhost:7687 neo4j motdepasse
puis ouvrir http://127.0.0.1:8050
"""
import argparse
import os
import sys
import time
from datetime import datetime

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from dash import Dash, dcc, html, Input, Output, State, dash_table, ctx, ALL, no_update

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dashboard.store import Store, SHIP_COLORS, scenario_label, ROOT  # noqa: E402

INK, QUIET, LINE, BG, ACCENT = "#e6f1ff", "#8fa8c4", "#1e3a56", "#0d1b2e", "#00e5ff"
CYAN, ORANGE, PANEL = "#00e5ff", "#ff8c00", "#0d1b2e"
GRID = "rgba(0,229,255,.10)"
GOOD, WARN, BAD = "#00e676", "#ffb300", "#ff5252"
NEON = dict(cyan="#00e5ff", orange="#ff8c00", green="#00e676", pink="#ff2d95", yellow="#ffd24a", violet="#a78bfa")
FONT = "Rajdhani, Segoe UI, system-ui, Helvetica, Arial, sans-serif"
# rampes séquentielles à une seule teinte, du sombre (valeur faible) au clair : houle, CO₂, occupation
SEA_SCALE = [[0, "#0b2a4a"], [0.25, "#0f5c8a"], [0.5, "#0aa5c8"], [0.75, "#00e5ff"], [1, "#c8fbff"]]
HEAT_WARM = [[0, "#14213a"], [0.3, "#7a3a10"], [0.65, "#ff8c00"], [1, "#ffe066"]]


LEG_COLS = {"de": "De", "vers": "Vers", "jour_dep": "Jour dép.", "h_dep": "Heure dép.", "jour_arr": "Jour arr.",
            "h_arr": "Heure arr.", "route": "Route", "vitesse_kn": "Vitesse moy. (kn)",
            "vitesse_min_kn": "Vitesse min (kn)", "vitesse_max_kn": "Vitesse max (kn)",
            "p_depassement_securite": "P(Hs > sécurité)", "distance_nm": "Distance (nm)",
            "carburant_t": "Carburant (t)", "co2_t": "CO₂ (t)", "ets_eur": "ETS (€)", "malades": "Malades",
            "hs_max_m": "Hs max (m)"}
CALL_COLS = {"ordre": "N°", "port": "Port", "jour": "Jour", "arrivee_h": "Arrivée (h)", "depart_h": "Départ (h)",
             "mode": "Accostage", "prise_quai": "Branché à quai", "satisfaction": "Satisfaction (pts)",
             "cout_eur": "Coût (€)"}
RES_NAMES = {"berth": "heure de quai", "ships": "quota de navires", "pax": "quota de passagers",
             "mega": "quota de mégapaquebots", "ops": "prise électrique"}
DAY_TICKS = dict(tickvals=[24 * d for d in range(8)], ticktext=[f"J{d}" for d in range(8)])


def fmt(x, unit="", dec=0):
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return "—"
    s = f"{x:,.{dec}f}".replace(",", " ")
    return f"{s} {unit}".strip()


def card(title, value, sub=None, tone=None, accent=None):
    """Carte d'indicateur : filet de couleur à gauche, titre néon, grand chiffre lumineux."""
    col = tone or accent or CYAN
    return html.Div([
        html.Div(title, className="kpi-title", style=dict(color=col)),
        html.Div(value, className="kpi-value", style=dict(color=tone, textShadow=f"0 0 12px {tone}") if tone else None),
        html.Div(sub or "", className="kpi-sub"),
    ], className="kpi", style=dict(borderLeftColor=col))


def kpi_row(*cards):
    return html.Div(list(cards), className="kpi-row")


def hero(title, headline, stats):
    """Bannière de synthèse : une phrase et 3-4 chiffres clés."""
    return html.Div([
        html.Div(title, className="hero-title"),
        html.Div(headline, className="hero-headline"),
        html.Div([html.Div([html.Div(v, className="hero-stat-value"), html.Div(l, className="hero-stat-label")])
                  for v, l in stats], className="hero-stats"),
    ], className="hero")


def table(df, page_size=12):
    df = df.copy()
    for c in df.columns:   # bool/NaN -> texte lisible
        df[c] = df[c].map(lambda v: "oui" if v is True else ("non" if v is False else ("" if isinstance(v, float) and np.isnan(v) else v)))
    return dash_table.DataTable(
        data=df.to_dict("records"), columns=[{"name": c, "id": c} for c in df.columns],
        page_size=page_size, sort_action="native", style_as_list_view=True,
        style_table=dict(overflowX="auto", borderRadius="10px"),
        style_cell=dict(fontFamily=FONT, fontSize="16px", padding="9px 12px", textAlign="left",
                        border="none", borderBottom="1px solid rgba(0,229,255,.12)", whiteSpace="normal", height="auto",
                        maxWidth="520px", color=INK, backgroundColor="transparent"),
        style_header=dict(background="#0f2740", fontWeight=700, color=CYAN, fontSize="14px",
                          textTransform="uppercase", letterSpacing=".07em", borderBottom=f"2px solid {CYAN}"),
        style_data_conditional=[{"if": {"row_index": "odd"}, "backgroundColor": "rgba(0,229,255,.045)"}])


def base_layout(fig, h=420, **kw):
    kw.setdefault("margin", dict(l=40, r=20, t=40, b=40))
    fig.update_layout(height=h, font=dict(family=FONT, size=15, color=INK),
                      paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                      hoverlabel=dict(bgcolor="#0a1626", font=dict(color=INK, family=FONT, size=14), bordercolor=CYAN),
                      **kw)
    fig.update_xaxes(gridcolor=GRID, zerolinecolor=LINE, linecolor=LINE, tickfont=dict(color=QUIET, size=14))
    fig.update_yaxes(gridcolor=GRID, zerolinecolor=LINE, linecolor=LINE, tickfont=dict(color=QUIET, size=14))
    return fig


def section(title, *children, note=None):
    return html.Div([html.H3(title),
                     html.Div(note, className="panel-note") if note else None,
                     *children], className="card-panel")


# ---------------------------------------------------------------------------------------------
def default_assistant_factory(neo4j=None):
    """Connexion paresseuse : Neo4j (paramètres --neo4j, sinon ceux du docker-compose) + LLM si configuré."""
    def make():
        from fc.assistant import Assistant, Neo4jRunner
        env = os.environ
        uri, user, pwd = neo4j or (env.get("NEO4J_URI", "bolt://localhost:7687"),
                                   env.get("NEO4J_USER") or env.get("NEO4J_USERNAME") or "neo4j",
                                   env.get("NEO4J_PASSWORD", "fleetconductor"))
        return Assistant(Neo4jRunner(uri, user, pwd, database=env.get("NEO4J_DATABASE") or None))
    return make


def build_app(store: Store, assistant_factory=None):
    app = Dash(__name__, title="Fleet Conductor", suppress_callback_exceptions=True)
    from fc.simulate import Job
    sim_job = Job()
    cmp_holder = {}

    def get_comparateur():
        if "c" not in cmp_holder:
            from fc.comparateur import Comparateur
            cmp_holder["c"] = Comparateur(store.dir)
        return cmp_holder["c"]

    holder = dict(assistant=None, error=None, factory=assistant_factory or default_assistant_factory(store_neo4j(store)))

    def get_assistant():
        if holder["assistant"] is None:
            try:
                holder["assistant"], holder["error"] = holder["factory"](), None
            except Exception as e:  # noqa: BLE001
                holder["error"] = str(e)
        return holder["assistant"]
    ship_opts = [{"label": f"{s} · {r['name']}", "value": s} for s, r in store.ships.iterrows()]
    port_opts = [{"label": f"{p} · {r['name']}", "value": p} for p, r in store.ports.iterrows()]

    def tab(label, value):
        return dcc.Tab(label=label, value=value, className="tab-item", selected_className="tab-item--selected")

    def serve_layout():
        # relu à chaque ouverture de la page : le scénario du jour apparaît sans redémarrer l'application
        store.reload_scenarios()
        sc_opts = [{"label": scenario_label(n), "value": n} for n in store.names]
        tabs = dcc.Tabs(id="tabs", value="overview", className="tabs-bar", parent_className="tabs-parent", children=[
            tab("Vue d'ensemble", "overview"), tab("Carte", "map"), tab("Fiche navire", "ship"), tab("Quais", "berths"),
            tab("Prix de congestion", "congestion"), tab("Alertes", "alerts"), tab("Scénarios", "compare"),
            tab("Front de Pareto", "pareto"), tab("Sensibilité", "sens"), tab("Simulateur", "sim"),
            tab("Comparateur de trajet", "trajet"), tab("Graphe Neo4j", "graphe"), tab("Assistant IA", "assistant"),
        ])

        return html.Div([
            html.Div([
                html.Div([
                    html.Div([html.Div("Fleet Conductor", className="brand-title"),
                              html.Div("Centre de contrôle de la flotte · Méditerranée", className="brand-sub")]),
                    html.Div([html.Div("Opérationnel", className="badge badge-green"),
                              html.Div("8 navires · 7 jours", className="badge badge-orange"),
                              html.Div(id="clock", className="badge badge-cyan")], className="badges"),
                ], className="header-row"),
                html.Div(className="header-line"),
            ], className="app-header"),
            html.Div([
                html.Div([
                    html.Div("🛠 Filtres & contrôle", className="side-title"),
                    html.Div("Scénario :", className="side-label"),
                    dcc.Dropdown(id="scenario", options=sc_opts, value=store.today_name() or store.names[0], clearable=False),
                    html.Div("Navigation :", className="side-label"),
                    tabs,
                    html.Div("Chaque scénario est un plan de flotte optimal, calculé par génération de colonnes.",
                             className="side-note"),
                ], className="sidebar"),
                html.Div([html.Div(id="content"),
                          html.Div("Fleet Conductor · génération de colonnes · graphe Neo4j · ESSAI, recherche opérationnelle",
                                   className="footer")]),
            ], className="layout"),
            dcc.Interval(id="clock-tick", interval=1000),
            dcc.Store(id="chat-hist", data=[]),
        ], style=dict(minHeight="100vh"))

    app.layout = serve_layout

    from dashboard.graphe_tab import register as register_graphe
    register_graphe(app, store)

    @app.callback(Output("clock", "children"), Input("clock-tick", "n_intervals"))
    def clock(_):
        return datetime.now().strftime("%H:%M:%S")

    # ---- routage des onglets ----
    @app.callback(Output("content", "children"), Input("tabs", "value"), Input("scenario", "value"))
    def render(tab, sc):
        if tab == "overview":
            return overview(store, sc)
        if tab == "map":
            return map_tab(store, sc)
        if tab == "ship":
            return ship_tab_shell(ship_opts)
        if tab == "berths":
            return berths_shell(port_opts)
        if tab == "congestion":
            return congestion_tab(store, sc)
        if tab == "alerts":
            return alerts_tab(store, sc)
        if tab == "pareto":
            return pareto_tab(store)
        if tab == "sens":
            return sens_tab(store)
        if tab == "sim":
            return sim_tab(store, sim_job)
        if tab == "trajet":
            return trajet_tab(store, get_comparateur())
        if tab == "graphe":
            from dashboard.graphe_tab import graphe_tab
            return graphe_tab(store, sc, hero, section)
        if tab == "assistant":
            return assistant_tab(get_assistant(), holder["error"])
        return compare_tab(store)

    @app.callback(Output("sim-tick", "disabled"), Output("sim-out", "children", allow_duplicate=True),
                  Input("sim-go", "n_clicks"),
                  State("sim-meteo", "value"), State("sim-saison", "value"), State("sim-fuel", "value"),
                  State("sim-ets", "value"), State("sim-sat", "value"), State("sim-ports", "value"),
                  State("sim-day", "value"), prevent_initial_call=True)
    def sim_start(_n, meteo, saison, fuel, ets, sat, ports, day):
        spec = dict(meteo=meteo, saison=float(saison), carburant=float(fuel), ets=float(ets),
                    satisfaction=float(sat), fermetures=[(p, None if day == "all" else int(day)) for p in (ports or [])])
        if os.environ.get("VERCEL"):
            # en ligne (Vercel) : pas de calcul en arrière-plan, chaque requête peut arriver sur une autre
            # instance ; on calcule donc dans la requête elle-même et on renvoie directement le résultat
            from fc.simulate import solve
            try:
                res = solve(spec, log=lambda *_: None)
            except Exception as e:  # noqa: BLE001
                res = dict(ok=False, erreur=f"Erreur pendant le calcul : {e}", spec=spec)
            return True, sim_result(store, res)
        if not sim_job.start(spec):
            return False, no_update
        return False, section("Calcul en cours", html.Div("Démarrage…", className="panel-note"))

    @app.callback(Output("sim-log", "children"), Output("sim-out", "children"), Output("sim-tick", "disabled", allow_duplicate=True),
                  Input("sim-tick", "n_intervals"), prevent_initial_call=True)
    def sim_poll(_n):
        logv = html.Pre("\n".join(sim_job.lines[-8:]) or "…", className="cypher sim-log")
        if sim_job.running:
            return logv, no_update, False
        if sim_job.result is None:
            return no_update, no_update, True
        return logv, sim_result(store, sim_job.result), True

    @app.callback(Output("chat-hist", "data"), Output("ask-q", "value"),
                  Input("ask-go", "n_clicks"), Input("ask-q", "n_submit"), Input({"type": "ask-ex", "index": ALL}, "n_clicks"),
                  State("ask-q", "value"), State("ask-engine", "value"), State("chat-hist", "data"),
                  prevent_initial_call=True)
    def ask(_go, _sub, ex_clicks, q, engine, hist):
        from fc.assistant import EXAMPLE_QUESTIONS
        trig = ctx.triggered_id
        if isinstance(trig, dict):
            if not any(ex_clicks):
                return no_update, no_update
            q = EXAMPLE_QUESTIONS[trig["index"]]
        if not (q or "").strip():
            return no_update, no_update
        asst = get_assistant()
        if asst is None:
            res = dict(answer=f"Pas de connexion à Neo4j : {holder['error']}", cypher="", rows=[], engine="", note="")
        else:
            res = asst.ask(q, engine=engine)
        rows = [{k: (", ".join(map(str, v)) if isinstance(v, list) else v) for k, v in r.items()} for r in res["rows"][:50]]
        item = dict(q=q, answer=res["answer"], cypher=res["cypher"], params=res.get("params") or {},
                    rows=rows, n=len(res["rows"]), engine=res["engine"], note=res.get("note", ""))
        return [item] + (hist or [])[:9], ""

    @app.callback(Output("chat-log", "children"), Input("chat-hist", "data"))
    def show_chat(hist):
        return chat_view(hist)

    @app.callback(Output("sens-body", "children"), Input("sens-sc", "value"), prevent_initial_call=True)
    def upd_sens(name):
        return sens_body(store, name)

    @app.callback(Output("map-fig", "figure"), Output("map-state", "children"),
                  Input("map-t", "value"), Input("scenario", "value"), Input("map-ref", "value"))
    def upd_map(t, sc, ref):
        return map_figure(store, sc, t, ref), map_state(store, sc, t, ref)

    @app.callback(Output("tr-de", "options"), Output("tr-vers", "options"), Output("tr-de", "value"),
                  Output("tr-vers", "value"), Input("tr-ship", "value"), State("tr-de", "value"),
                  State("tr-vers", "value"))
    def tr_ports(ship, de, vers):
        c = get_comparateur()
        ps = c.ports_possibles(ship)
        opts = [{"label": f"{p} · {store.ports.loc[p, 'name']}", "value": p} for p in ps if p in store.ports.index]
        de = de if de in ps else ps[0]
        vers = vers if vers in ps and vers != de else next(p for p in ps if p != de)
        return opts, opts, de, vers

    @app.callback(Output("tr-body", "children"),
                  Input("tr-ship", "value"), Input("tr-de", "value"), Input("tr-vers", "value"),
                  Input("tr-jour", "value"), Input("tr-meteo", "value"),
                  Input("tr-w-conso", "value"), Input("tr-w-duree", "value"), Input("tr-w-confort", "value"))
    def tr_update(ship, de, vers, jour, meteo, wc, wd, wk):
        return trajet_body(store, get_comparateur(), ship, de, vers, jour, meteo, dict(conso=wc, duree=wd, confort=wk))

    @app.callback(Output("imp-fig", "figure"), Output("imp-tab", "children"), Input("imp-leg", "value"))
    def upd_imposed(v):
        if not v:
            return go.Figure(), None
        return imposed_figure(store, v)

    @app.callback(Output("map-tick", "disabled"), Output("map-play", "children"),
                  Input("map-play", "n_clicks"), State("map-tick", "disabled"), prevent_initial_call=True)
    def play(n, disabled):
        return (not disabled), ("Pause" if disabled else "Lecture")

    @app.callback(Output("map-t", "value"), Input("map-tick", "n_intervals"), State("map-t", "value"),
                  prevent_initial_call=True)
    def advance(_, t):
        return 0 if t >= 168 else t + 3

    @app.callback(Output("ship-body", "children"), Input("ship-sel", "value"), Input("scenario", "value"))
    def upd_ship(s, sc):
        return ship_body(store, sc, s)

    @app.callback(Output("berth-body", "children"), Input("port-sel", "value"), Input("scenario", "value"))
    def upd_berth(p, sc):
        return berth_body(store, sc, p)

    @app.callback(Output("pareto-detail", "children"), Input("pareto-fig", "clickData"),
                  State("pareto-sc", "value"))
    def pareto_click(click, psc):
        pid = None
        if click and click.get("points"):
            pid = click["points"][0].get("customdata")
        return pareto_detail(store, psc, pid)

    @app.callback(Output("pareto-fig", "figure"), Output("pareto-steps", "children"), Input("pareto-sc", "value"))
    def pareto_sc(psc):
        return pareto_figure(store, psc), pareto_steps(store, psc)

    return app


# ---------------------------------------------------------------------------------------------
def overview(store, sc):
    S = store.scenarios[sc]
    r = S["res"]
    k = r["kpi"]
    fc = r.get("premier_arrive", {}).get("kpi")
    naive = r.get("reference_naive")
    cards = kpi_row(
        card("💶 Coût total", fmt(k["cost"], "€"), "carburant + ETS + escales"),
        card("🌿 CO₂", fmt(k["co2"], "t"), f"{fmt(k['fuel_t'], 't')} de carburant", accent=NEON["green"]),
        card("🏷️ Coût EU ETS", fmt(k["ets"], "€"), accent=NEON["orange"]),
        card("🌊 Malades attendus", fmt(k["sick"], "", 0), "norme ISO 2631-1", accent=NEON["pink"]),
        card("⚓ Escales", fmt(k["calls"]), f"satisfaction {fmt(k['sat'] / 1000, 'k pts')}", accent=NEON["yellow"]),
        card("⚡ Bilan FuelEU flotte", fmt(k["cb"] / 1e6, "t CO₂e"),
             "excédent (mise en commun)" if k["cb"] >= 0 else "déficit : pénalité",
             tone=GOOD if k["cb"] >= 0 else BAD),
    )
    banner = None
    if naive:
        stats = [(fmt(naive["cost"] - k["cost"], "€"), "économisés face à la référence naïve"),
                 (f"{100 * (naive['co2'] - k['co2']) / naive['co2']:.0f} %", "de CO₂ en moins "
                  f"({fmt(naive['co2'] - k['co2'], 't')})")]
        if fc:
            stats.append((fmt(fc["F"] - k["F"], "€"), "gagnés par la coordination (prix de l'anarchie)"))
        if "lp" in r:
            gap = r.get("ecart", 0) or 0
            stats.append(("0 %" if gap < 1e-6 else f"{100 * gap:.2f} %", "écart à la borne inférieure : plan prouvé optimal"))
        banner = hero(f"{scenario_label(sc)} · 8 navires · 7 jours",
                      "Le plan de flotte coordonné coûte moins cher, pollue moins et reste confortable pour les passagers.",
                      stats)

    rows = [dict(Plan="Coordination centrale (optimum)", **{"Coût (€)": fmt(k["cost"]), "CO₂ (t)": fmt(k["co2"]),
                                                            "Malades": fmt(k["sick"]), "Objectif F (€)": fmt(k["F"])})]
    if fc:
        rows.append(dict(Plan="Premier arrivé (sans coordination)", **{
            "Coût (€)": fmt(fc["cost"]), "CO₂ (t)": fmt(fc["co2"]), "Malades": fmt(fc["sick"]),
            "Objectif F (€)": fmt(fc["F"])}))
    if naive:
        rows.append(dict(Plan="Référence naïve (route courte, vitesse de service)", **{
            "Coût (€)": fmt(naive["cost"]), "CO₂ (t)": fmt(naive["co2"]), "Malades": fmt(naive["sick"]),
            "Objectif F (€)": "—"}))
    bits = []
    if fc:
        bits.append(f"Prix de l'anarchie : {fmt(fc['F'] - k['F'], '€')} de plus sans coordination.")
    if naive:
        bits.append(f"La référence naïve coûte {fmt(naive['cost'] - k['cost'], '€')} et "
                    f"{fmt(naive['co2'] - k['co2'], 't')} de CO₂ de plus.")
    solver = (f"Génération de colonnes : {r.get('iterations', '—')} itération(s), {r.get('colonnes', '—')} colonnes, "
              f"écart à la borne {r.get('ecart', 0):.1e}, {r.get('secondes', 0):.0f} s.") if "lp" in r else ""
    itin = pd.DataFrame([dict(Navire=f"{s} · {store.ships.loc[s, 'name']}", Itinéraire=v)
                         for s, v in sorted(r.get("itineraires", {}).items())])
    extra = []
    if r.get("navires_modifies"):
        extra.append(section(f"Replanification : {r['port_ferme']} fermé le jour {r['jour']}", table(pd.DataFrame(
            [dict(Navire=s, Avant=v["avant"], Après=v["apres"]) for s, v in r["navires_modifies"].items()])),
            note="Seuls les navires dont la suite d'escales change sont listés."))
    return html.Div([banner, cards,
                     section("Comparaison des plans", table(pd.DataFrame(rows)), note=" ".join(bits)),
                     *extra,
                     section("Itinéraires retenus", table(itin, page_size=10), note=solver)])


# ---------------------------------------------------------------------------------------------
ROUTE_DASH = {"la plus courte": "solid", "évite la houle": "dash", "variante": "dashdot", "routage météo": "dot"}


def map_tab(store, sc):
    others = [n for n in store.names if n != sc]
    ref_default = "calme" if sc != "calme" and "calme" in others else None
    blocks = [
        section("Flotte et houle", html.Div([
            html.Button("Lecture", id="map-play", n_clicks=0, className="map-play"),
            html.Div(dcc.Slider(id="map-t", min=0, max=168, step=3, value=42,
                                marks={24 * d: f"J{d}" for d in range(8)}), style=dict(flex="1")),
            html.Div([html.Div("Comparer avec :", className="side-label", style=dict(margin="0 0 2px")),
                      dcc.Dropdown(id="map-ref", options=[{"label": scenario_label(n), "value": n} for n in others],
                                   value=ref_default, placeholder="aucun scénario", clearable=True)],
                     style=dict(width="300px", marginLeft="18px")),
        ], style=dict(display="flex", alignItems="center")),
            dcc.Interval(id="map-tick", interval=900, disabled=True),
            dcc.Graph(id="map-fig", config=dict(displayModeBar=False)),
            html.Div(id="map-state"),
            note="Une couleur par navire ; la flèche au milieu de chaque trajet donne le sens de navigation. "
                 "Style du trait = type de route : plein = la plus courte, tirets = évite la houle, "
                 "points = routage météo. Avec « Comparer avec », le plan de référence apparaît en gris "
                 "et les trajets qui changent sont surlignés."),
    ]
    if store.nav_imposee:
        blocks.append(imposed_section(store))
    return html.Div(blocks)


def _arrow_angle(lat, lon):
    """Angle (degrés, sens horaire depuis le nord) du milieu d'un tracé, à l'échelle de la carte."""
    k = len(lat) // 2
    a, b = max(k - 1, 0), min(k + 1, len(lat) - 1)
    return float(np.degrees(np.arctan2(lon[b] - lon[a], 1.27 * (lat[b] - lat[a]))))


def _seq(geo_legs):
    return [l["vers"] for l in geo_legs][:-1]


def compare_plans(store, sc, ref):
    """Statut de chaque navire : itinéraire identique, même boucle en sens inverse, ou modifié."""
    A, B = store.scenarios[ref]["geo"], store.scenarios[sc]["geo"]
    rows, changed = [], set()
    for s in sorted(B):
        a = [(l["de"], l["vers"]) for l in A.get(s, [])]
        b = [(l["de"], l["vers"]) for l in B[s]]
        ka = {(l["de"], l["vers"], l["jour"], l.get("kind")) for l in A.get(s, [])}
        for l in B[s]:
            if (l["de"], l["vers"], l["jour"], l.get("kind")) not in ka:
                changed.add((s, l["de"], l["vers"], l["jour"]))
        pa, pb = _seq(A.get(s, [])), _seq(B[s])
        if a == b and all((s, l["de"], l["vers"], l["jour"]) not in changed for l in B[s]):
            st = "identique"
        elif a == b:
            st = "mêmes escales, route ou jour changé"
        elif sorted(pa) == sorted(pb) and pa == pb[::-1]:
            st = "même boucle, sens inversé"
        elif sorted(pa) == sorted(pb):
            st = "mêmes ports, ordre changé"
        else:
            st = "escales différentes"
        rows.append({"Navire": f"{s} · {store.ships.loc[s, 'name']}",
                     scenario_label(ref): " → ".join(pa), scenario_label(sc): " → ".join(pb), "Changement": st})
    return pd.DataFrame(rows), changed


def map_figure(store, sc, t, ref=None):
    """Carte hors ligne : houle (heatmap), terre (masque), routes, ports, navires."""
    S = store.scenarios[sc]
    weather = S["res"].get("meteo") or "calme"
    start = S["res"].get("meteo_debut")
    try:
        grid = store.hs_grid(weather, t, start=start, scenario=sc)
    except Exception:  # noqa: BLE001  (fichier météo absent ou illisible : carte sans houle)
        grid = None
    wlabel = os.path.basename(weather) + (f", départ le {start}" if start else "")
    if grid is None:
        wlabel += ", houle non disponible ici"
    lla, llo, land = store.land_grid()
    fig = go.Figure()
    if grid is not None:
        hla, hlo, hs = grid
        fig.add_trace(go.Heatmap(x=hlo, y=hla, z=hs, zmin=0, zmax=6, colorscale=SEA_SCALE, hoverongaps=False,
                                 colorbar=dict(title="Hs (m)", thickness=12, len=0.6, outlinewidth=0),
                                 hovertemplate="Hs %{z:.1f} m<extra></extra>"))
    fig.add_trace(go.Heatmap(x=llo, y=lla, z=land, colorscale=[[0, "#1a2a3d"], [1, "#1a2a3d"]],
                             showscale=False, hoverinfo="skip"))
    changed = set()
    if ref and ref in store.scenarios and ref != sc:
        _, changed = compare_plans(store, sc, ref)
        lat, lon = [], []
        for s, legs in store.scenarios[ref]["geo"].items():
            for l in legs:
                lat += l["lat"] + [None]
                lon += l["lon"] + [None]
        fig.add_trace(go.Scatter(x=lon, y=lat, mode="lines", line=dict(width=7, color="rgba(200,210,225,0.28)"),
                                 name=f"Référence : {scenario_label(ref)}", hoverinfo="skip"))
    ax, ay, aang, acol, atxt = [], [], [], [], []
    for s, legs in S["geo"].items():
        name = f"{s} {store.ships.loc[s, 'name']}"
        for k, l in enumerate(legs):
            kind = l.get("kind") or "la plus courte"
            txt = f"{name}<br>{l['de']} → {l['vers']}, jour {l['jour']}<br>{kind}, {l['v']} kn"
            hot = (s, l["de"], l["vers"], l["jour"]) in changed
            if hot:
                fig.add_trace(go.Scatter(x=l["lon"], y=l["lat"], mode="lines", showlegend=False, hoverinfo="skip",
                                         line=dict(width=11, color=SHIP_COLORS[s]), opacity=0.35))
                txt += "<br><b>changé par rapport à la référence</b>"
            if k == 0:
                fig.add_trace(go.Scatter(x=[None], y=[None], mode="lines", legendgroup=s, name=name,
                                         line=dict(width=2.6, color=SHIP_COLORS[s])))
            fig.add_trace(go.Scatter(x=l["lon"], y=l["lat"], mode="lines", legendgroup=s, name=name,
                                     showlegend=False, hovertext=txt, hoverinfo="text",
                                     line=dict(width=3.6 if hot else 2.6, color=SHIP_COLORS[s],
                                               dash=ROUTE_DASH.get(kind, "solid"))))
            m = len(l["lat"]) // 2
            ax.append(l["lon"][m]); ay.append(l["lat"][m]); aang.append(_arrow_angle(l["lat"], l["lon"]))
            acol.append(SHIP_COLORS[s]); atxt.append(txt)
    fig.add_trace(go.Scatter(x=ax, y=ay, mode="markers", showlegend=False, hovertext=atxt, hoverinfo="text",
                             marker=dict(symbol="triangle-up", size=11, angle=aang, color=acol,
                                         line=dict(width=1, color="#06101c"))))
    for kind, dash in ROUTE_DASH.items():
        if kind == "variante":
            continue
        fig.add_trace(go.Scatter(x=[None], y=[None], mode="lines", name=kind, legendgroup="types",
                                 line=dict(color="#c8d2e1", width=2.4, dash=dash)))
    P = store.ports
    fig.add_trace(go.Scatter(x=P.lon, y=P.lat, mode="markers+text", text=P.port_id, textposition="top right",
                             textfont=dict(size=10, color="#bfe9ff"), marker=dict(size=5, color="#e6f1ff"),
                             hovertext=P.name, hoverinfo="text", showlegend=False))
    pos = store.positions(sc, t)
    fig.add_trace(go.Scatter(x=pos.lon, y=pos.lat, mode="markers+text", text=pos.ship,
                             textposition="bottom center", textfont=dict(size=11, color=INK),
                             marker=dict(size=15, color=[SHIP_COLORS[s] for s in pos.ship],
                                         line=dict(width=2, color="#e6f1ff")),
                             hovertext=pos.ship + " : " + pos.etat, hoverinfo="text", showlegend=False))
    d, h = int(t // 24), int(t % 24)
    title = f"Jour {d}, {h:02d} h — météo « {wlabel} »"
    if changed:
        title += f" · {len(changed)} trajet(s) changé(s) par rapport à « {scenario_label(ref)} »"
    elif ref and ref != sc:
        title += f" · aucun trajet changé par rapport à « {scenario_label(ref)} »"
    base_layout(fig, h=640, title=dict(text=title, x=0.01),
                legend=dict(orientation="h", y=-0.06, font=dict(size=11)))
    fig.update_xaxes(range=[-6, 36.5], showgrid=False, zeroline=False, title=None, ticksuffix="°")
    # 1 degré de latitude ≈ 1,27 degré de longitude à 38° N
    fig.update_yaxes(range=[30, 46.2], showgrid=False, zeroline=False, scaleanchor="x", scaleratio=1.27,
                     ticksuffix="°")
    fig.update_layout(plot_bgcolor="#06101c", margin=dict(l=40, r=10, t=40, b=10))
    return fig


def map_state(store, sc, t, ref=None):
    pos = store.positions(sc, t).sort_values("ship")
    pos["Navire"] = pos.ship + " · " + pos.ship.map(store.ships["name"])
    out = [table(pos[["Navire", "etat"]].rename(columns={"etat": "Situation"}), page_size=8)]
    if ref and ref in store.scenarios and ref != sc:
        df, changed = compare_plans(store, sc, ref)
        n = int((df["Changement"] != "identique").sum())
        out.append(html.H3(f"Ce qui change entre « {scenario_label(ref)} » et « {scenario_label(sc)} » : "
                           f"{n} navire(s) sur {len(df)}", style=dict(marginTop="18px")))
        out.append(table(df, page_size=8))
    return html.Div(out)


# --- Escales imposées : la navigation seule s'adapte ------------------------------------------
IMPOSED_MODES = [("sans_adaptation", "Sans adaptation (trajet prévu)", "rgba(220,228,240,0.55)", "solid"),
                 ("navigation_v1", "3 routes figées, vitesse constante", "#4fa3ff", "solid"),
                 ("navigation_v2", "Routage météo + vitesse variable", ORANGE, "solid")]


def _imposed_rows(d):
    rows = []
    for k, x in enumerate(d["trajets"]):
        if "navigation_v2" not in x:
            continue
        a, b = x["sans_adaptation"], x["navigation_v2"]
        rows.append(dict(id=k, ship=x["ship"], trajet=f"{x['de']} → {x['vers']}", jour=x["jour_dep"],
                         gain=a["malades"] - b["malades"], route=b["kind"],
                         route_change=a["lat"] != b["lat"]))
    return sorted(rows, key=lambda r: (-r["route_change"], -r["gain"]))


def imposed_section(store):
    key = next(iter(store.nav_imposee))
    d = store.nav_imposee[key]
    rows = _imposed_rows(d)
    opts = [{"label": f"{r['ship']} · {r['trajet']} · jour {r['jour']}"
                      + (" · route changée" if r["route_change"] else "")
                      + (f" · −{r['gain']:.0f} malades" if r["gain"] >= 0.5 else ""), "value": f"{key}|{r['id']}"}
            for r in rows]
    tot = {m: d[m] for m, *_ in IMPOSED_MODES}
    pa = d.get("parametres", {})
    summary = pd.DataFrame([{"Navigation": lab, "Coût des trajets (€)": fmt(tot[m]["cout"], "€"),
                             "CO₂ (t)": f"{tot[m]['co2']:,.0f}".replace(",", " "),
                             "Malades": f"{tot[m]['malades']:,.0f}"} for m, lab, *_ in IMPOSED_MODES])
    return section(
        f"Escales imposées : plan « {scenario_label(pa.get('plan', 'calme'))} » exécuté sous « {pa.get('meteo', 'mistral')} »",
        html.Div([table(summary)], style=dict(marginBottom="14px")),
        html.Div([html.Div("Trajet :", className="side-label", style=dict(margin="0 10px 0 0")),
                  dcc.Dropdown(id="imp-leg", options=opts, value=opts[0]["value"] if opts else None,
                               clearable=False, style=dict(width="560px"))],
                 style=dict(display="flex", alignItems="center")),
        dcc.Graph(id="imp-fig", config=dict(displayModeBar=False)),
        html.Div(id="imp-tab"),
        note="Les escales sont vendues des mois à l'avance : quand le mistral arrive, seule la navigation "
             "(route, horaire, vitesse) peut s'adapter, les ports restent les mêmes. Gris : trajet prévu pour la "
             "météo calme ; bleu : meilleure des 3 routes figées à vitesse constante ; orange : routage météo "
             "et vitesse variable. Les trajets dont la route change sont en tête de liste.")


def imposed_figure(store, value):
    key, k = value.split("|")
    d = store.nav_imposee[key]
    x = d["trajets"][int(k)]
    pa = d.get("parametres", {})
    lats = [v for m, *_ in IMPOSED_MODES if m in x for v in x[m]["lat"]]
    lons = [v for m, *_ in IMPOSED_MODES if m in x for v in x[m]["lon"]]
    pad = 1.2
    la0, la1, lo0, lo1 = min(lats) - pad, max(lats) + pad, min(lons) - pad * 1.3, max(lons) + pad * 1.3
    t_mid = 24 * x["jour_dep"] + 19 + 0.5 * x["sans_adaptation"]["dist"] / max(x["sans_adaptation"]["v"], 1)
    hla, hlo, hs = store.hs_grid(pa.get("meteo", "mistral"), t_mid)
    lla, llo, land = store.land_grid()
    fig = go.Figure()
    fig.add_trace(go.Heatmap(x=hlo, y=hla, z=hs, zmin=0, zmax=6, colorscale=SEA_SCALE, hoverongaps=False,
                             colorbar=dict(title="Hs (m)", thickness=12, len=0.7, outlinewidth=0),
                             hovertemplate="Hs %{z:.1f} m<extra></extra>"))
    fig.add_trace(go.Heatmap(x=llo, y=lla, z=land, colorscale=[[0, "#1a2a3d"], [1, "#1a2a3d"]],
                             showscale=False, hoverinfo="skip"))
    for m, lab, col, dash in IMPOSED_MODES:
        if m not in x:
            continue
        r = x[m]
        vtxt = f"{r['v']} kn" if r["vmin"] == r["vmax"] else f"{r['vmin']}–{r['vmax']} kn"
        fig.add_trace(go.Scatter(x=r["lon"], y=r["lat"], mode="lines", name=f"{lab} : {r['dist']} milles",
                                 line=dict(width={"sans_adaptation": 9, "navigation_v1": 3.2}.get(m, 4),
                                           color=col, dash=dash),
                                 hovertext=f"{lab}<br>{r['kind']}, {r['dist']} milles, {vtxt}<br>"
                                           f"Hs max {r['hs_max']:.1f} m, {r['malades']:.0f} malades",
                                 hoverinfo="text"))
    P = store.ports.loc[[x["de"], x["vers"]]]
    fig.add_trace(go.Scatter(x=P.lon, y=P.lat, mode="markers+text", text=P.name, textposition="top right",
                             textfont=dict(size=12, color=INK), marker=dict(size=9, color=INK),
                             showlegend=False, hoverinfo="skip"))
    base_layout(fig, h=460, title=dict(text=f"{x['ship']} {store.ships.loc[x['ship'], 'name']} : "
                                            f"{P.name.iloc[0]} → {P.name.iloc[1]}, jour {x['jour_dep']}, houle "
                                            f"au milieu du trajet", x=0.01),
                legend=dict(orientation="h", y=-0.08, font=dict(size=11)))
    fig.update_xaxes(range=[lo0, lo1], showgrid=False, zeroline=False, ticksuffix="°")
    fig.update_yaxes(range=[la0, la1], showgrid=False, zeroline=False, scaleanchor="x", scaleratio=1.27,
                     ticksuffix="°")
    fig.update_layout(plot_bgcolor="#06101c", margin=dict(l=40, r=10, t=40, b=10))
    rows = []
    for m, lab, *_ in IMPOSED_MODES:
        if m in x:
            r = x[m]
            rows.append({"Navigation": lab, "Route": r["kind"], "Distance (milles)": r["dist"],
                         "Vitesse (kn)": f"{r['v']}" if r["vmin"] == r["vmax"] else f"{r['vmin']} à {r['vmax']}",
                         "Hs max (m)": f"{r['hs_max']:.1f}", "Coût (€)": fmt(r["cout"], "€"),
                         "Malades": f"{r['malades']:.0f}"})
    return fig, table(pd.DataFrame(rows))


# ---------------------------------------------------------------------------------------------
def ship_tab_shell(ship_opts):
    return html.Div([
        html.Div(dcc.Dropdown(id="ship-sel", options=ship_opts, value="S1", clearable=False),
                 style=dict(width="360px", marginBottom="16px")),
        html.Div(id="ship-body")])


def ship_body(store, sc, s):
    S = store.scenarios[sc]
    r = S["res"]
    sh = store.ships.loc[s]
    calls = S["calls"][S["calls"].ship == s]
    legs = S["legs"][S["legs"].ship == s]
    specs = pd.DataFrame([
        ("Armateur", sh["company_id"]), ("Classe", sh["ship_class"]), ("Mise en service", int(sh["build_year"])),
        ("Jauge brute", fmt(sh["gt"], "GT")), ("Longueur × largeur", f"{sh['loa_m']} × {sh['beam_m']} m"),
        ("Tirant d'eau", f"{sh['draft_m']} m"), ("Passagers / équipage", f"{fmt(sh['pax_max'])} / {fmt(sh['crew'])}"),
        ("Vitesse service / max", f"{sh['speed_service_kn']} / {sh['speed_max_kn']} kn"),
        ("Vitesse économique", f"{sh['v_eco']:.1f} kn"),
        ("Carburant", f"{sh['main_fuel']}" + (" + épurateur" if str(sh['scrubber']).lower() == "true" else "")),
        ("Prise électrique à quai", "oui" if str(sh["shore_power"]).lower() == "true" else "non"),
        ("Houle max (confort / sécurité)", f"{sh['hs_comfort_max_m']} / {sh['hs_safety_max_m']} m"),
        ("Port d'attache", sh["homeport_id"]),
    ], columns=["Caractéristique", "Valeur"])
    ch = r.get("chosen_J", {}).get(s, {})
    solo = r.get("solo", {}).get(s)
    col = SHIP_COLORS[s]
    cards = [card("Coût", fmt(ch.get("cost"), "€"), accent=col), card("CO₂", fmt(ch.get("co2"), "t"), accent=col),
             card("Malades attendus", fmt(ch.get("sick"), "", 1), accent=col),
             card("Escales", str(len(calls)), accent=col)]
    if solo:
        delta = ch.get("J", 0) - solo["J"]
        cards.append(card("Coût de la coordination", fmt(delta, "€"),
                          "écart à son meilleur plan s'il était seul", tone=WARN if delta > 1 else None))
    parts = [kpi_row(*cards)]
    if solo and abs(ch.get("J", 0) - solo["J"]) > 1:
        parts.append(section("Vue navire : seul en mer contre plan de flotte", table(pd.DataFrame([
            dict(Plan="Seul en mer", Itinéraire=solo["itineraire"]),
            dict(Plan="Plan de flotte", Itinéraire=r["itineraires"][s])])),
            note="Ce que ce navire cède pour que la flotte entière fasse mieux (section 7.1)."))
    if len(legs):
        fig = go.Figure()
        x = legs.de + "→" + legs.vers
        fig.add_trace(go.Bar(x=x, y=legs.carburant_t, name="Carburant (t)", marker_color=SHIP_COLORS[s]))
        err = None
        if "vitesse_min_kn" in legs:
            err = dict(type="data", symmetric=False, array=legs.vitesse_max_kn - legs.vitesse_kn,
                       arrayminus=legs.vitesse_kn - legs.vitesse_min_kn, color=QUIET, thickness=1.5, width=6)
        fig.add_trace(go.Scatter(x=x, y=legs.vitesse_kn, name="Vitesse moyenne et plage (kn)", yaxis="y2",
                                 mode="lines+markers", error_y=err,
                                 line=dict(color="#e6f1ff", width=2), marker=dict(size=8, color="#e6f1ff",
                                                                                  line=dict(width=2, color=PANEL))))
        fig.add_hline(y=sh["v_eco"], line_dash="dot", line_color=QUIET, yref="y2",
                      annotation_text="vitesse économique", annotation_position="top left")
        base_layout(fig, h=320, yaxis=dict(title="carburant (t)"),
                    yaxis2=dict(title="vitesse (kn)", overlaying="y", side="right", showgrid=False),
                    legend=dict(orientation="h", y=1.15))
        parts.append(section("Trajets", dcc.Graph(figure=fig, config=dict(displayModeBar=False)),
                             table(legs.drop(columns=["ship"]).rename(columns=LEG_COLS), page_size=8)))
    parts.append(html.Div([
        html.Div(section("Escales", table(calls.drop(columns=["ship"]).rename(columns=CALL_COLS), page_size=8)),
                 style=dict(flex="3")),
        html.Div(section("Fiche technique", table(specs, page_size=20)), style=dict(flex="2")),
    ], style=dict(display="flex", gap="16px", alignItems="flex-start")))
    return html.Div(parts)


# ---------------------------------------------------------------------------------------------
def berths_shell(port_opts):
    return html.Div([
        html.Div(dcc.Dropdown(id="port-sel", options=port_opts, value="CIV", clearable=False),
                 style=dict(width="360px", marginBottom="16px")),
        html.Div(id="berth-body")])


def berth_body(store, sc, p):
    S = store.scenarios[sc]
    calls = S["calls"]
    caps = S["caps"]
    allc = calls.copy()
    allc["t0"] = 24 * allc.jour + allc.arrivee_h
    allc["t1"] = 24 * allc.jour + allc.depart_h
    # vue d'ensemble : escales de la flotte par port et par jour
    ports = sorted(allc.port.unique())
    Z = np.full((len(ports), 8), np.nan)
    tender = np.zeros((len(ports), 8))
    for _, row in allc.iterrows():
        i, d = ports.index(row.port), int(row.jour)
        if row["mode"] == "mouillage":
            tender[i, d] += 1
        else:
            Z[i, d] = (0 if np.isnan(Z[i, d]) else Z[i, d]) + 1
    free = np.full_like(Z, np.nan)
    if len(caps):
        for i, pp in enumerate(ports):
            for d in range(8):
                v = caps[(caps.port == pp) & (caps.jour == d)].quais_libres
                if len(v):
                    free[i, d] = v.iloc[0]
    def cell(i, d):
        parts = []
        if not np.isnan(Z[i, d]):
            parts.append(f"{int(Z[i, d])}/{'' if np.isnan(free[i, d]) else int(free[i, d])}")
        if tender[i, d]:
            parts.append(f"{int(tender[i, d])} mouillage")
        return " + ".join(parts)
    txt = [[cell(i, d) for d in range(8)] for i in range(len(ports))]
    heat = go.Figure(go.Heatmap(z=np.where(np.isnan(Z), 0, Z / np.maximum(free, 1)), x=[f"J{d}" for d in range(8)],
                                y=ports, text=txt, texttemplate="%{text}", colorscale=HEAT_WARM, zmin=0, zmax=1,
                                colorbar=dict(title="occupation des<br>quais libres"),
                                hovertemplate="%{y} %{x} : %{text} (navires de la flotte / quais libres)<extra></extra>"))
    base_layout(heat, h=60 + 26 * len(ports))
    # Gantt du port choisi
    pc = allc[allc.port == p]
    g = go.Figure()
    for _, row in pc.iterrows():
        g.add_trace(go.Bar(x=[row.t1 - row.t0], base=[row.t0], y=[row.ship], orientation="h",
                           marker_color=SHIP_COLORS[row.ship], name=row.ship, showlegend=False,
                           hovertemplate=f"{row.ship} J{row.jour} {row.arrivee_h}h–{row.depart_h}h, {row['mode']}"
                                         + (", branché" if row.prise_quai else "") + "<extra></extra>"))
    if len(caps):
        cp = caps[caps.port == p]
        note = (f"{store.ports.loc[p, 'name']} : {int(cp.quais_total.iloc[0])} quai(s) au total ; "
                f"quais laissés libres par les autres compagnies, de J0 à J7 : "
                + ", ".join(str(int(v)) for v in cp.quais_libres))
        quotas = [c for c in ("quota_navires_libre", "quota_pax_libre", "quota_mega_libre", "prises_libres")
                  if c in cp and cp[c].notna().any()]
        for c in quotas:
            note += f" ; {c.replace('_', ' ')} : " + ", ".join(str(int(v)) for v in cp[c])
    else:
        note = ""
    base_layout(g, h=max(180, 70 + 40 * max(1, pc.ship.nunique())),
                xaxis=dict(range=[0, 168], title="heure de la croisière", **DAY_TICKS))
    content = [dcc.Graph(figure=g, config=dict(displayModeBar=False))] if len(pc) else \
        [html.Div("Aucun navire de la flotte n'y fait escale dans ce scénario.", style=dict(color=QUIET))]
    return html.Div([
        section(f"Occupation à {p}", *content, note=note),
        section("Escales de la flotte par port et par jour", dcc.Graph(figure=heat, config=dict(displayModeBar=False)),
                note="Chaque case : navires de la flotte à quai / quais encore libres ce jour-là (les escales au "
                     "mouillage, par chaloupes, sont comptées à part). Plus la case est foncée, plus le port est saturé."),
    ])


# ---------------------------------------------------------------------------------------------
def congestion_tab(store, sc):
    C = store.scenarios[sc]["cong"]
    if not len(C):
        return section("Prix de congestion", html.Div("Aucune ressource saturée dans ce scénario."))
    C = C.copy()
    priced = C[C.prix_congestion_eur.notna()]
    sat = C[C.prix_congestion_eur.isna()]
    parts = []
    if len(priced):
        agg = priced.groupby(["port", "jour"]).prix_congestion_eur.sum().reset_index()
        ports = sorted(agg.port.unique())
        Z = np.zeros((len(ports), 8))
        for _, r in agg.iterrows():
            Z[ports.index(r.port), int(r.jour)] = r.prix_congestion_eur
        fig = go.Figure(go.Heatmap(z=Z, x=[f"J{d}" for d in range(8)], y=ports, colorscale=HEAT_WARM,
                                   text=[[fmt(v, "€") if v else "" for v in row] for row in Z], texttemplate="%{text}",
                                   colorbar=dict(title="€", lenmode="pixels", len=160, thickness=12, outlinewidth=0),
                                   hovertemplate="%{y} %{x} : %{z:,.0f} €<extra></extra>"))
        base_layout(fig, h=max(230, 80 + 34 * len(ports)))
        top = priced.sort_values("prix_congestion_eur", ascending=False).head(15)
        top = top.assign(heure=top.heure.map(lambda h: "" if pd.isna(h) else f"{int(h)} h"))
        top = top.drop(columns=["sature_par_trafic_de_fond"]).assign(
            ressource=top.ressource.map(RES_NAMES), prix_congestion_eur=top.prix_congestion_eur.map(lambda v: fmt(v, "€")))
        top = top.rename(columns={"ressource": "Ressource", "port": "Port", "jour": "Jour", "heure": "Heure",
                                  "prix_congestion_eur": "Prix de congestion"})
        parts.append(section("Valeur des ressources saturées par la flotte", dcc.Graph(
            figure=fig, config=dict(displayModeBar=False)), table(top),
            note="Prix de congestion = opposé de la variable duale : ce que gagnerait la flotte avec une unité de "
                 "ressource en plus (une heure de quai, une escale, un passager de quota)."))
    else:
        parts.append(section("Valeur des ressources saturées par la flotte",
                             html.Div("Aucune ressource n'est disputée entre navires de la flotte dans ce scénario."),
                             note="Les prix de congestion apparaissent quand plusieurs navires veulent la même ressource."))
    if len(sat):
        s2 = sat.groupby(["port", "ressource"]).jour.apply(lambda x: ", ".join(f"J{int(d)}" for d in sorted(set(x))))
        s2 = s2.reset_index()
        s2["ressource"] = s2.ressource.map(RES_NAMES)
        parts.append(section("Ressources déjà prises par les autres compagnies", table(
            s2.rename(columns={"port": "Port", "ressource": "Ressource", "jour": "Jours"})),
            note="Interdites d'emblée dans les sous-problèmes."))
    return html.Div(parts)


# ---------------------------------------------------------------------------------------------
def alerts_tab(store, sc):
    S = store.scenarios[sc]
    legs = S["legs"].copy()
    rows = []
    for _, l in legs.iterrows():
        sh = store.ships.loc[l.ship]
        if l.hs_max_m > sh["hs_safety_max_m"]:
            lvl = "critique"
        elif l.hs_max_m > sh["hs_comfort_max_m"]:
            lvl = "inconfort"
        elif l.malades >= 5:
            lvl = "mal de mer"
        else:
            continue
        rows.append(dict(Niveau=lvl, Navire=l.ship, Trajet=f"{l.de} → {l.vers}", Départ=f"J{l.jour_dep} {l.h_dep} h",
                         **{"Hs max (m)": l.hs_max_m, "Seuil confort (m)": sh["hs_comfort_max_m"],
                            "Malades attendus": l.malades}))
    meteo = pd.DataFrame(rows)
    P = store.ports
    reg = []
    for _, l in legs.iterrows():
        a, b = bool(P.loc[l.de, "eu_member"]), bool(P.loc[l.vers, "eu_member"])
        if a != b:
            reg.append(dict(Navire=l.ship, Trajet=f"{l.de} → {l.vers}",
                            Règle="EU ETS 50 % et FuelEU 50 % (trajet UE / hors UE)", Effet=f"{fmt(l.ets_eur, '€')} d'ETS"))
    calls = S["calls"]
    for _, c in calls.iterrows():
        pr = P.loc[c.port]
        q = []
        if not pd.isna(pr["max_ships_per_day"]):
            q.append(f"{int(pr['max_ships_per_day'])} navires/jour")
        if not pd.isna(pr["max_pax_per_day"]):
            q.append(f"{fmt(pr['max_pax_per_day'])} passagers/jour")
        if not pd.isna(pr["max_megaships_per_day"]):
            q.append(f"{int(pr['max_megaships_per_day'])} mégapaquebot/jour")
        if q:
            reg.append(dict(Navire=c.ship, Trajet=f"escale {c.port} J{c.jour}", Règle="Quota local : " + ", ".join(q),
                            Effet="respecté par le plan"))
        if c["mode"] == "mouillage":
            reg.append(dict(Navire=c.ship, Trajet=f"escale {c.port} J{c.jour}", Règle="Débarquement par chaloupes",
                            Effet="satisfaction réduite de 10 %"))
    k = S["res"]["kpi"]
    fe = card("Bilan FuelEU de la flotte", fmt(k["cb"] / 1e6, "t CO₂e"),
              "excédent : aucune pénalité grâce à la mise en commun" if k["cb"] >= 0 else "déficit : pénalité due",
              tone=GOOD if k["cb"] >= 0 else BAD)
    seca = card("SECA Méditerranée", "0,10 % S", "HFO seulement avec épurateur (S3, S5)", accent=NEON["yellow"])
    return html.Div([
        kpi_row(fe, seca, card("Alertes météo", str(len(meteo)), "trajets à surveiller",
                               accent=BAD if len(meteo) else GOOD)),
        section("Alertes météo", table(meteo) if len(meteo) else html.Div("Aucun trajet au-delà des seuils.",
                                                                          style=dict(color=QUIET)),
                note="Critique : houle au-delà du seuil de sécurité (exclu par le modèle, ne doit jamais apparaître). "
                     "Inconfort : au-delà du seuil de confort. Mal de mer : 5 malades attendus ou plus."),
        section("Points réglementaires", table(pd.DataFrame(reg), page_size=10)),
    ])


# ---------------------------------------------------------------------------------------------
def compare_tab(store):
    syn = store.synthese
    rows = []
    for n in store.names:
        k = store.scenarios[n]["res"]["kpi"]
        bonus = n.startswith("fermeture_")
        rows.append({"Scénario": scenario_label(n), "Coût (€)": fmt(k["cost"]), "CO₂ (t)": fmt(k["co2"]),
                     "Malades": fmt(k["sick"]), "Escales": fmt(k["calls"]),
                     "Objectif F (€)": "— (inclut le bonus de stabilité)" if bonus else fmt(k["F"])})
    figs = []

    def pair(title, labels, values, unit, note):
        f = go.Figure(go.Bar(x=labels, y=values, marker_color=["#3b5675", CYAN], text=[fmt(v, unit) for v in values],
                             textposition="outside", cliponaxis=False, width=0.55))
        base_layout(f, h=300, title=dict(text=title, x=0.01, font=dict(size=17, color=CYAN)), yaxis=dict(rangemode="tozero"),
                    margin=dict(l=50, r=20, t=50, b=40))
        figs.append(html.Div([dcc.Graph(figure=f, config=dict(displayModeBar=False)),
                              html.Div(note, className="panel-note", style=dict(marginTop="6px", marginBottom="0"))],
                             className="card-panel", style=dict(flex="1", minWidth="300px", marginBottom="0")))
    if "plan_calme_sous_mistral" in syn and "mistral" in syn:
        m, c = syn["plan_calme_sous_mistral"], syn["mistral"]["central"]
        what = "l'ordre des escales et les horaires changent"
        if "calme" in store.scenarios and "mistral" in store.scenarios:
            df_, _ = compare_plans(store, "mistral", "calme")
            n = int((df_["Changement"] != "identique").sum())
            inv = int((df_["Changement"] == "même boucle, sens inversé").sum())
            what = (f"{n} navire(s) changent d'itinéraire" + (f", dont {inv} qui inversent leur boucle" if inv else "")
                    + " (onglet Carte, « Comparer avec »)")
        pair("Mistral : malades attendus", ["Plan calme non replanifié", "Plan recalculé"], [m["sick"], c["sick"]], "",
             f"Même coût à {fmt(abs(m['cost'] - c['cost']), '€')} près : {what}.")
    if "haute_saison" in syn:
        c, f_ = syn["haute_saison"]["central"], syn["haute_saison"]["premier_arrive"]
        pair("Haute saison : objectif de la flotte", ["Premier arrivé", "Coordination centrale"], [f_["F"], c["F"]], "€",
             f"Prix de l'anarchie : {fmt(f_['F'] - c['F'], '€')} ({100 * (f_['F'] - c['F']) / c['F']:.1f} %).")
    if "calme" in syn:
        c, nv = syn["calme"]["central"], syn["calme"]["naive"]
        pair("Semaine calme : émissions de CO₂", ["Référence naïve", "Plan optimisé"], [nv["co2"], c["co2"]], "t",
             f"Vitesse adaptée à l'horaire et route choisie : {100 * (nv['co2'] - c['co2']) / nv['co2']:.0f} % de CO₂ "
             f"et {fmt(nv['cost'] - c['cost'], '€')} de moins.")
    extra = []
    for tag, v in getattr(store, "vss", {}).items():
        d, st = v["deterministe"], v["stochastique"]
        p = v.get("parametres", {})
        lignes = [("Coût agrégé moyen (€)", "J_moyen", "{:,.0f}"), ("Coût agrégé P90 (€)", "J_p90", "{:,.0f}"),
                  ("Coût d'exploitation (€)", "cout_moyen", "{:,.0f}"), ("CO₂ (t)", "co2_moyen", "{:,.0f}"),
                  ("Malades (moyenne)", "malades_moyen", "{:,.1f}"), ("Malades (P90)", "malades_p90", "{:,.1f}"),
                  ("Trajets au-delà du seuil de sécurité", "trajets_dangereux_moyen", "{:.2f}")]
        df = pd.DataFrame([{"Indicateur": lab, "Plan déterministe": f.format(d[k]).replace(",", " "),
                            "Plan stochastique": f.format(st[k]).replace(",", " ")} for lab, k, f in lignes])
        meteo = os.path.splitext(os.path.basename(str(p.get("meteo", tag))))[0]
        err = (f"erreur sur Hs {100 * p.get('sigma0', 0.08):.0f} % + {100 * p.get('sigma_jour', 0.04):.0f} %/jour, "
               f"décalage des tempêtes {p.get('decalage_h_jour', 2):g} h/jour")
        extra.append(section(
            f"Météo incertaine · {meteo} · {err}", table(df),
            note=f"Plan stochastique : coût espéré sur {p.get('K', '?')} prévisions et P(Hs > seuil) ≤ "
                 f"{p.get('alpha', 0.1):.0%}. Valeur de la solution stochastique (VSS) : "
                 f"{fmt(v['VSS_eur'], '€')} par semaine. Une VSS proche de zéro veut dire que le plan "
                 f"déterministe est déjà robuste à l'erreur de prévision."))
    return html.Div([
        html.Div(figs, style=dict(display="flex", gap="20px", flexWrap="wrap", marginBottom="20px")),
        section("Tableau comparatif des scénarios", table(pd.DataFrame(rows))),
        *extra,
    ])


# ---------------------------------------------------------------------------------------------
PARETO_NAMES = {"A-cout_min": "Coût min", "A-co2_min": "CO₂ min", "A-satisfaction_max": "Satisf. max"}


def plabel(pid):
    return PARETO_NAMES.get(pid, pid)


def _front_points(store, psc):
    """Tous les points, la courbe coût-satisfaction (non dominée en 2D) et les variantes bas carbone
    (non dominées en 3D grâce au CO2 seulement)."""
    pts = store.pareto[psc]["points"]
    par = [p for p in pts if p["pareto"]]
    curve, best = [], -1.0
    for p in sorted(par, key=lambda p: (p["cost"], -p["sat"])):
        if p["sat"] > best + 1e-6:
            curve.append(p)
            best = p["sat"]
    low = [p for p in par if p not in curve]
    return pts, curve, low


SIM_REF = {("calme", 1.0): "calme", ("mistral", 1.0): "mistral", ("calme", 1.4): "haute_saison"}


def sim_tab(store, job):
    ports = [{"label": f"{r['name']} ({p})", "value": p} for p, r in store.ports.sort_values("name").iterrows()]
    days = [{"label": "Toute la semaine", "value": "all"}] + [{"label": f"Jour {d}", "value": str(d)} for d in range(1, 7)]
    sp = (job.spec or {}) if (job.running or job.result) else {}

    def ctl(label, comp, note=None):
        return html.Div([html.Div(label, className="side-label", style=dict(marginTop="0")), comp,
                         html.Div(note, className="panel-note", style=dict(margin="4px 0 0")) if note else None],
                        style=dict(minWidth="0"))
    marks = lambda d: {k: dict(label=v, style=dict(color=QUIET)) for k, v in d.items()}  # noqa: E731
    controls = html.Div([
        ctl("Météo de la semaine", dcc.RadioItems(id="sim-meteo", value=sp.get("meteo", "calme"), inline=True,
                                                   className="ask-radio", options=[
            {"label": " Calme", "value": "calme"}, {"label": " Mistral", "value": "mistral"},
            {"label": " Meltem", "value": "meltem"}])),
        ctl("Saison", dcc.RadioItems(id="sim-saison", value=sp.get("saison", 1.0), inline=True, className="ask-radio",
                                     options=[{"label": " Normale", "value": 1.0}, {"label": " Haute (+40 %)", "value": 1.4}]),
            "occupation des ports par les autres compagnies"),
        ctl("Prix des carburants", dcc.Slider(id="sim-fuel", min=0.5, max=2, step=0.1, value=sp.get("carburant", 1.0),
                                              marks=marks({0.5: "−50 %", 1: "actuel", 1.5: "+50 %", 2: "×2"}))),
        ctl("Prix du CO₂ (EU ETS, €/t)", dcc.Slider(id="sim-ets", min=0, max=200, step=10, value=sp.get("ets", 70),
                                                    marks=marks({0: "0", 70: "70 (actuel)", 140: "140", 200: "200"}))),
        ctl("Valeur de la satisfaction", dcc.Slider(id="sim-sat", min=0, max=2, step=0.25, value=sp.get("satisfaction", 1.0),
                                                    marks=marks({0: "0", 1: "actuelle", 2: "×2"})),
            "plus elle est élevée, plus le plan privilégie les belles escales"),
        ctl("Fermer des ports", html.Div([
            dcc.Dropdown(id="sim-ports", options=ports, multi=True, placeholder="aucun port fermé",
                         value=[p for p, _ in sp.get("fermetures", [])]),
            dcc.Dropdown(id="sim-day", options=days, clearable=False, style=dict(marginTop="8px"),
                         value=next((("all" if d is None else str(d)) for _, d in sp.get("fermetures", [])), "3"))]),
            "un port de départ ne peut pas être fermé le jour 0 ou 7"),
    ], style=dict(display="grid", gridTemplateColumns="repeat(auto-fit, minmax(260px, 1fr))", gap="22px 28px"))
    return html.Div([
        hero("Simulateur · et si… ?",
             "Changez la situation, puis relancez l'optimisation : le plan optimal de la flotte est recalculé "
             "en direct et comparé au plan de référence.",
             [("15 à 60 s", "par calcul (plus long si les prix changent)"), ("0 %", "écart à la borne : toujours optimal"),
              ("8 navires", "replanifiés ensemble, capacités partagées")]),
        section("Situation à simuler", controls,
                html.Div(html.Button("Lancer l'optimisation", id="sim-go", n_clicks=0, className="map-play ask-btn"),
                         style=dict(marginTop="20px")),
                html.Div(id="sim-log", style=dict(marginTop="14px"))),
        dcc.Interval(id="sim-tick", interval=1000, disabled=not job.running),
        html.Div(id="sim-out", children=sim_result(store, job.result) if (job.result and not job.running) else None),
    ])


def sim_result(store, r):
    if not r:
        return None
    sp = r.get("spec", {})
    if not r.get("kpi"):
        return section("Aucun plan possible", html.Div(r.get("erreur", ""), style=dict(color=BAD, fontSize="17px")))
    k = r["kpi"]
    ref = SIM_REF.get((sp.get("meteo"), float(sp.get("saison", 1.0))))
    R = store.scenarios.get(ref) if ref else None
    pname = store.ports["name"].to_dict()
    desc = [dict(calme="semaine calme", mistral="coup de mistral", meltem="meltem fort")[sp["meteo"]]]
    if sp.get("saison", 1) != 1:
        desc.append("haute saison")
    if sp.get("carburant", 1) != 1:
        desc.append(f"carburant {100 * (sp['carburant'] - 1):+.0f} %")
    if sp.get("ets", 70) != 70:
        desc.append(f"CO₂ à {sp['ets']:.0f} €/t")
    if sp.get("satisfaction", 1) != 1:
        desc.append(f"satisfaction ×{sp['satisfaction']:g}")
    for p, d in sp.get("fermetures", []):
        desc.append(f"{pname.get(p, p)} fermé " + ("toute la semaine" if d is None else f"le jour {d}"))

    def delta(key, unit, dec=0, good_down=True):
        if not R:
            return None, None
        dv = k[key] - R["res"]["kpi"][key]
        if abs(dv) < 10 ** -dec / 2:
            return "identique à la référence", None
        tone = GOOD if (dv < 0) == good_down else WARN
        return f"{'+' if dv > 0 else '−'}{fmt(abs(dv), unit, dec)} vs référence", tone
    cards = []
    for title, key, unit, dec, gd in (("Objectif optimisé", "F", "€", 0, True), ("Coût total", "cost", "€", 0, True),
                                      ("CO₂", "co2", "t", 0, True),
                                      ("Malades attendus", "sick", "", 0, True), ("Escales", "calls", "", 0, False)):
        sub, tone = delta(key, unit, dec, gd)
        cards.append(card(title, fmt(k[key], unit, dec), sub, accent=tone))
    rows, changed = [], 0
    for s, cs in r["itineraires"].items():
        sim_txt = " → ".join(f"J{c['jour']} {pname.get(c['port'], c['port'])}" for c in cs)
        ref_txt, diff = "", ""
        if R is not None and len(R["calls"]):
            rc = R["calls"][R["calls"].ship == s].sort_values("jour")
            ref_txt = " → ".join(f"J{int(x.jour)} {pname.get(x.port, x.port)}" for x in rc.itertuples())
            same = {(x.port, int(x.jour)) for x in rc.itertuples()} == {(c["port"], c["jour"]) for c in cs}
            diff = "inchangé" if same else "modifié"
            changed += not same
        rows.append({"Navire": store.ships.loc[s, "name"], "Plan de référence": ref_txt, "Plan simulé": sim_txt,
                     "Changement": diff})
    head = (f"{changed} navire(s) sur 8 changent d'itinéraire par rapport au plan de référence."
            if R is not None else "Pas de plan de référence enregistré pour cette météo et cette saison.")
    note = r.get("erreur") or ""
    gap_txt = "0 %" if abs(r["ecart"]) < 1e-6 else f"{100 * r['ecart']:.2f} %"
    return html.Div([
        hero("Résultat de la simulation · " + ", ".join(desc),
             head + f" Plan prouvé optimal (écart à la borne {gap_txt}), calculé en {r['secondes']:.0f} s.",
             [(fmt(k["cost"], "€"), "coût de la semaine"), (fmt(k["co2"], "t"), "de CO₂"),
              (f"{k['sick']:.0f}", "passagers malades attendus")]),
        html.Div(note, className="bubble-note") if note else None,
        kpi_row(*cards),
        section("Itinéraires navire par navire", table(pd.DataFrame(rows), page_size=8),
                note="Référence : " + (scenario_label(ref) if ref else "aucune")
                     + ". La situation est supposée connue avant le départ : toute la semaine est replanifiée. "
                       "L'objectif optimisé est coût + inconfort − valeur de la satisfaction : un coût plus élevé "
                       "peut venir d'escales plus nombreuses ou plus attractives."),
    ])


def store_neo4j(store):
    return getattr(store, "neo4j_params", None)


def assistant_tab(asst, error):
    from fc.assistant import EXAMPLE_QUESTIONS
    if asst is None:
        status = [html.Span("Neo4j : non connecté", className="chip chip-bad")]
        online = bool(os.environ.get("VERCEL"))
        help_ = html.Div([
            html.Div("L'assistant interroge la base Neo4j en ligne (Neo4j Aura), qui ne répond pas pour le moment : "
                     "elle se met en pause après quelques jours sans utilisation. Réessayez dans quelques minutes ; "
                     "le graphe reste visible dans l'onglet « Graphe Neo4j ».", className="panel-note")
            if online else
            html.Div("L'assistant interroge le graphe Neo4j. Démarrez-le puis rechargez la page :", className="panel-note"),
            None if online else
            html.Pre("docker compose up -d\npython tools/neo4j_tools.py load\npython tools/neo4j_tools.py writeback",
                     className="cypher"),
            html.Div(f"Détail : {error}", className="panel-note")])
    else:
        llm = asst.llm
        status = [html.Span("Neo4j : connecté", className="chip chip-ok"),
                  html.Span(f"LLM : {llm.label}" if llm.available else "LLM : non configuré (moteur à règles)",
                            className="chip chip-ok" if llm.available else "chip chip-warn")]
        help_ = None
    return html.Div([
        hero("Assistant IA · graphe de connaissances",
             "Posez une question en français : l'assistant la traduit en requête Cypher, interroge Neo4j "
             "et rédige la réponse.",
             [("Texte → Cypher", "traduction de la question par un LLM ou par des règles"),
              ("Lecture seule", "toute requête qui modifierait le graphe est refusée"),
              ("Traçable", "la requête exécutée est affichée sous chaque réponse")]),
        section("Poser une question", html.Div(status, className="chips"), help_,
                html.Div([dcc.Input(id="ask-q", type="text", debounce=False, n_submit=0, className="ask-input",
                                    placeholder="Ex. : quels navires seraient touchés si Naples ferme le jour 3 ?"),
                          html.Button("Demander", id="ask-go", n_clicks=0, className="map-play ask-btn")],
                         className="ask-row"),
                html.Div([html.Span("Moteur :", className="ask-label"),
                          dcc.RadioItems(id="ask-engine", value="auto", inline=True, className="ask-radio",
                                         options=[{"label": " Automatique", "value": "auto"},
                                                  {"label": " Règles", "value": "rules"},
                                                  {"label": " LLM", "value": "llm"}])], className="ask-row2"),
                html.Div([html.Button(q, id={"type": "ask-ex", "index": i}, n_clicks=0, className="ask-ex")
                          for i, q in enumerate(EXAMPLE_QUESTIONS)], className="ask-examples")),
        html.Div(id="chat-log"),
    ])


def chat_view(hist):
    if not hist:
        return section("Conversation", html.Div("Aucune question pour l'instant. Cliquez sur un exemple ci-dessus.",
                                                className="panel-note"))
    out = []
    for it in hist:
        params = ", ".join(f"${k} = {v!r}" for k, v in it["params"].items()) if it.get("params") else ""
        body = [html.Div(it["q"], className="bubble-q"),
                html.Div([dcc.Markdown(it["answer"], className="bubble-md"),
                          html.Div(it["note"], className="bubble-note") if it.get("note") else None,
                          html.Div(it["engine"], className="chip chip-engine") if it["engine"] else None],
                         className="bubble-a")]
        if it["cypher"]:
            body.append(html.Details([html.Summary(f"Requête Cypher exécutée · {it['n']} ligne(s)"),
                                      html.Pre(it["cypher"] + (f"\n// paramètres : {params}" if params else ""),
                                               className="cypher")], className="cypher-box"))
        if it["rows"]:
            body.append(table(pd.DataFrame(it["rows"]), page_size=8))
        out.append(html.Div(body, className="card-panel chat-item"))
    return html.Div(out)


def sens_tab(store):
    if not store.sens:
        return section("Analyse de sensibilité", html.Div("Lancez d'abord : python tools/sensitivity.py",
                                                         style=dict(color=QUIET)))
    names = sorted(store.sens, key=lambda n: (n != "calme", n))
    return html.Div([
        html.Div([html.Label("Semaine analysée", style=dict(fontSize="14px", color=QUIET)),
                  dcc.Dropdown(id="sens-sc", options=[{"label": scenario_label(n), "value": n} for n in names],
                               value=names[0], clearable=False, style=dict(width="300px"))],
                 style=dict(marginBottom="16px")),
        html.Div(id="sens-body", children=sens_body(store, names[0])),
    ])


def sens_body(store, name):
    S = store.sens[name]
    ref, v = S["reference"], pd.DataFrame(S["variantes"])
    d = int(round(100 * S["delta"]))
    ok = v.dropna(subset=["regret_eur"])
    labels = list(dict.fromkeys(v.libelle))
    lo, hi = v[v.variation.str.startswith("-")], v[v.variation.str.startswith("+")]

    def bars(col, title, xt):
        fig = go.Figure()
        for part, name_, color in ((lo, f"paramètre −{d} %", CYAN), (hi, f"paramètre +{d} %", ORANGE)):
            part = part.set_index("libelle").reindex(labels)
            fig.add_trace(go.Bar(y=labels, x=part[col], name=name_, orientation="h", marker_color=color,
                                 marker_line_width=0, hovertemplate="%{y}<br>" + name_ + " : %{x:.1f} %<extra></extra>"))
        fig.add_vline(x=0, line_color=QUIET, line_width=1)
        base_layout(fig, h=60 + 46 * len(labels), barmode="group", bargap=0.35, bargroupgap=0.08,
                    margin=dict(l=10, r=20, t=40, b=40),
                    legend=dict(orientation="h", y=1.0, yanchor="bottom", x=0.5, xanchor="center"))
        fig.update_xaxes(title=xt, ticksuffix=" %", zeroline=False)
        fig.update_yaxes(autorange="reversed", automargin=True)
        return dcc.Graph(figure=fig, config=dict(displayModeBar=False))

    worst = ok.loc[ok.regret_eur.idxmax()] if len(ok) else None
    stats = [(f"{v.escales_identiques_pct.mean():.0f} %", "des escales restent identiques en moyenne"),
             (f"{ok.regret_pct.max():.2f} %" if len(ok) else "—",
              "de surcoût au pire si l'on garde le plan sans le recalculer")]
    infeas = v[v.plan_ref_infaisable.fillna("") != ""]
    if len(infeas):
        stats.append((str(len(infeas)), "variante(s) où le plan doit être recalculé (capacités dépassées)"))
    head = hero(f"Analyse de sensibilité · {scenario_label(name)} · ±{d} %",
                "Chaque paramètre incertain varie seul ; on recalcule le plan optimal et on mesure ce qu'il "
                "en coûterait de garder le plan de référence.", stats)
    tab = v[["libelle", "variation", "source", "ecart_cout_pct", "ecart_co2_pct", "escales_identiques_pct",
             "navires_modifies", "regret_eur", "plan_ref_infaisable"]].rename(columns=dict(
        libelle="Paramètre", variation="Variation", source="Incertitude", ecart_cout_pct="Coût (%)",
        ecart_co2_pct="CO₂ (%)", escales_identiques_pct="Escales identiques (%)", navires_modifies="Navires modifiés",
        regret_eur="Regret (€)", plan_ref_infaisable="Remarque"))
    note = ("Regret = surcoût du plan de référence, gardé tel quel, par rapport au plan recalculé avec la nouvelle "
            "valeur du paramètre. Un regret faible veut dire que le plan est robuste à cette incertitude.")
    if worst is not None:
        note += f" Le plus grand regret vient de « {worst.libelle} » ({worst.variation}) : {fmt(worst.regret_eur, '€')}."
    return html.Div([
        head,
        html.Div([html.Div(section("Effet sur le coût de la flotte", bars("ecart_cout_pct", "", "écart de coût")),
                           style=dict(flex="1", minWidth="380px")),
                  html.Div(section("Stabilité du plan", bars("escales_identiques_pct", "", "escales identiques au plan de référence")),
                           style=dict(flex="1", minWidth="380px"))],
                 style=dict(display="flex", gap="20px", flexWrap="wrap")),
        section("Détail des variantes", table(tab, page_size=20), note=note),
    ])


def pareto_tab(store):
    if not store.pareto:
        return section("Front de Pareto", html.Div("Lancez d'abord : python run_pareto.py --scenario calme",
                                                   style=dict(color=QUIET)))
    names = sorted(store.pareto)
    return html.Div([
        html.Div([html.Label("Front calculé pour le scénario", style=dict(fontSize="12px", color=QUIET)),
                  dcc.Dropdown(id="pareto-sc", options=[{"label": scenario_label(n), "value": n} for n in names],
                               value=names[0], clearable=False, style=dict(width="280px"))],
                 style=dict(marginBottom="16px")),
        section("Coût, satisfaction et CO₂ : les compromis possibles",
                dcc.Graph(id="pareto-fig", config=dict(displayModeBar=False)),
                note="Chaque point est un plan de flotte optimal pour des seuils ε sur le CO₂ et la satisfaction "
                     "(méthode ε-contrainte augmentée). Couleur = CO₂. Cliquez sur un point pour voir ses itinéraires."),
        html.Div(id="pareto-steps"),
        html.Div(id="pareto-detail"),
    ])


def pareto_figure(store, psc):
    pts, curve, low = _front_points(store, psc)
    dom = [p for p in pts if not p["pareto"]]
    co2 = [p["co2"] for p in pts]
    marker = dict(colorscale=[[0, "#0f5c8a"], [0.5, "#00bcd4"], [1, "#c8fbff"]], cmin=min(co2), cmax=max(co2), line=dict(color=PANEL, width=1.5))
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=[p["cost"] / 1e6 for p in curve], y=[p["sat"] / 1e3 for p in curve], mode="lines",
                             line=dict(color="#5f7896", width=2, dash="dot"), hoverinfo="skip"))
    if dom:
        fig.add_trace(go.Scatter(x=[p["cost"] / 1e6 for p in dom], y=[p["sat"] / 1e3 for p in dom], mode="markers",
                                 marker=dict(size=9, color=PANEL, line=dict(color="#5f7896", width=1.5)),
                                 customdata=[p["id"] for p in dom], hovertemplate="%{customdata} (dominé)<extra></extra>"))
    hov = "%{text}<br>coût %{x:.2f} M€<br>satisfaction %{y:,.0f} k pts<br>CO₂ %{marker.color:,.0f} t<extra></extra>"
    fig.add_trace(go.Scatter(
        x=[p["cost"] / 1e6 for p in curve], y=[p["sat"] / 1e3 for p in curve], mode="markers+text",
        text=[plabel(p["id"]) for p in curve], textposition="top left", textfont=dict(size=11, color=QUIET),
        customdata=[p["id"] for p in curve], hovertemplate=hov,
        marker=dict(size=15, color=[p["co2"] for p in curve], colorbar=dict(title="CO₂ (t)", thickness=12, outlinewidth=0), **marker)))
    if low:
        fig.add_trace(go.Scatter(
            x=[p["cost"] / 1e6 for p in low], y=[p["sat"] / 1e3 for p in low], mode="markers+text",
            text=[plabel(p["id"]) for p in low], textposition="bottom right", textfont=dict(size=11, color=QUIET),
            customdata=[p["id"] for p in low], hovertemplate=hov,
            marker=dict(size=15, symbol="diamond", color=[p["co2"] for p in low], **marker)))
    base_layout(fig, h=460, xaxis=dict(title="coût de la flotte sur 7 jours (M€)"),
                yaxis=dict(title="satisfaction (milliers de points)"), showlegend=False,
                margin=dict(l=60, r=20, t=30, b=50))
    fig.add_annotation(x=0.01, y=0.99, xref="paper", yref="paper", showarrow=False, align="left",
                       text="● courbe coût–satisfaction   ◆ variante bas carbone   ○ point dominé",
                       font=dict(size=12, color=QUIET))
    return fig


def pareto_steps(store, psc):
    _, curve, low = _front_points(store, psc)
    rows = []
    for a, b in zip(curve[:-1], curve[1:]):
        dsat = b["sat"] - a["sat"]
        rows.append({"De → à": f"{plabel(a['id'])} → {plabel(b['id'])}",
                     "Satisfaction gagnée (k pts)": fmt(dsat / 1e3, "", 1),
                     "Coût en plus (€)": fmt(b["cost"] - a["cost"]),
                     "CO₂ en plus (t)": fmt(b["co2"] - a["co2"]),
                     "Coût marginal (€ / point)": fmt((b["cost"] - a["cost"]) / dsat, "", 2)})
    note = ("Le long de la courbe, chaque point de satisfaction coûte de plus en plus cher : les dernières escales "
            "prestigieuses sont les plus coûteuses. Le plan par défaut (poids w_sat = 3 €/point) s'arrête là où ce "
            "coût marginal dépasse 3 €.")
    parts = [section("Prix de la satisfaction le long de la courbe", table(pd.DataFrame(rows)), note=note)]
    if low:
        ref = min(curve, key=lambda q: abs(q["sat"] - low[0]["sat"]))
        lr = [{"Variante": plabel(p["id"]), "Coût (€)": fmt(p["cost"]), "CO₂ (t)": fmt(p["co2"]),
               "Satisfaction (k pts)": fmt(p["sat"] / 1e3, "", 1),
               "Par rapport à": plabel(min(curve, key=lambda q: abs(q["sat"] - p["sat"]))["id"]),
               "Écart coût (€)": fmt(p["cost"] - min(curve, key=lambda q: abs(q["sat"] - p["sat"]))["cost"]),
               "Écart CO₂ (t)": fmt(p["co2"] - min(curve, key=lambda q: abs(q["sat"] - p["sat"]))["co2"])}
              for p in low]
        parts.append(section("Variantes bas carbone", table(pd.DataFrame(lr)),
                             note="Ces plans ne sont pas sur la courbe coût–satisfaction, mais aucun autre plan ne fait "
                                  "mieux à la fois sur le coût, la satisfaction et le CO₂ : ils achètent des tonnes de "
                                  "CO₂ en moins."))
    return html.Div(parts)


def pareto_detail(store, psc, pid):
    pts, curve, _ = _front_points(store, psc)
    p = next((q for q in pts if q["id"] == pid), None) or curve[len(curve) // 2]
    cards = kpi_row(card("Point", plabel(p["id"]), "non dominé" if p["pareto"] else "dominé"),
                    card("Coût", fmt(p["cost"], "€")), card("CO₂", fmt(p["co2"], "t"), accent=NEON["green"]),
                    card("Satisfaction", fmt(p["sat"] / 1e3, "k pts"), accent=NEON["yellow"]),
                    card("Escales", fmt(p["calls"])), card("Malades attendus", fmt(p["sick"]), accent=NEON["pink"]))
    df = pd.DataFrame([{"Navire": f"{s} · {store.ships.loc[s, 'name']}", "Itinéraire": it,
                        "Coût (€)": fmt(p["per_ship"][s]["cost"]), "CO₂ (t)": fmt(p["per_ship"][s]["co2"])}
                       for s, it in sorted(p["plans"].items())])
    return section(f"Plan du point {plabel(p['id'])}", cards, table(df, page_size=8))


# ---------------------------------------------------------------------------------------------
def start_auto_jour(store, every_s=1800, retry_s=1800):
    """Toutes les 30 min : si le plan de la semaine qui commence aujourd'hui n'existe pas encore
    (premier lancement, ou passage à minuit), le calcule en arrière-plan avec la prévision réelle,
    puis le rend visible dans le tableau de bord (rechargement de la page)."""
    import datetime as _dt
    import subprocess
    import threading

    def loop():
        while True:
            today = _dt.date.today().isoformat()
            if not os.path.exists(os.path.join(store.dir, f"reel_prevision_{today}", "resultats.json")):
                print(f"[auto-jour] calcul du plan de la semaine du {today} (prévision Open-Meteo)…", flush=True)
                r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "scenario_du_jour.py"),
                                    "--date", today, "--results", store.dir], cwd=ROOT)
                if r.returncode == 0:
                    store.reload_scenarios()
                    print(f"[auto-jour] plan du {today} prêt : rechargez la page.", flush=True)
                else:
                    print(f"[auto-jour] échec, nouvel essai dans {retry_s // 60} min.", flush=True)
                    time.sleep(retry_s)
                    continue
            time.sleep(every_s)
    threading.Thread(target=loop, daemon=True, name="auto-jour").start()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default=None)
    ap.add_argument("--neo4j", nargs=3, metavar=("URI", "USER", "PASSWORD"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8050)))
    ap.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"),
                    help="0.0.0.0 pour rendre l'application accessible depuis un autre ordinateur (serveur en ligne)")
    ap.add_argument("--debug", action="store_true")
    ap.add_argument("--auto-jour", action="store_true",
                    help="calculer automatiquement chaque jour le plan de la semaine qui commence (prévision réelle)")
    a = ap.parse_args()
    store = Store(a.results, a.neo4j)
    store.neo4j_params = a.neo4j
    if a.auto_jour:
        start_auto_jour(store)
    build_app(store).run(debug=a.debug, port=a.port, host=a.host)


# --- Comparateur de trajet --------------------------------------------------------------------
def trajet_tab(store, cmp):
    from fc.comparateur import meteos_disponibles
    met = meteos_disponibles(store.dir)
    if not met:
        return section("Comparateur de trajet", html.Div(
            "Aucune météo calculée : lancez d'abord « python run.py » pour préparer les routes."))
    ship_opts = [{"label": f"{s} · {store.ships.loc[s, 'name']}", "value": s} for s in cmp.ships]
    met_default = "mistral" if "mistral" in met else next(iter(met))
    p_opts = [{"label": f"{p} · {store.ports.loc[p, 'name']}", "value": p}
              for p in cmp.ports_possibles("S1") if p in store.ports.index]

    def ctl(label, comp, help_=None):
        return html.Div([html.Div(label, className="side-label", style=dict(margin="0 0 4px")), comp,
                         html.Div(help_, className="panel-note", style=dict(margin="4px 0 0")) if help_ else None],
                        style=dict(flex="1", minWidth="180px"))

    def wslider(id_, v):
        return dcc.Slider(id=id_, min=0, max=3, step=0.25, value=v, marks={0: "0", 1: "1", 2: "2", 3: "3"})

    return html.Div([
        hero("Comparateur de trajet · aller d'un port à un autre",
             "Le système énumère toutes les façons de faire le trajet (routes, horaires, vitesses), les note sur "
             "la consommation, la durée, la sécurité et le confort, puis recommande le meilleur compromis.",
             [("4 critères", "consommation, durée, sécurité, confort"),
              ("Sécurité", "contrainte : au-delà du seuil de houle du navire, la variante est interdite"),
              ("Pareto", "variantes qu'aucune autre ne bat sur tous les critères")]),
        section("Trajet à comparer", html.Div([
            ctl("Navire", dcc.Dropdown(id="tr-ship", options=ship_opts, value="S1", clearable=False)),
            ctl("Départ", dcc.Dropdown(id="tr-de", options=p_opts, value="BCN", clearable=False)),
            ctl("Arrivée", dcc.Dropdown(id="tr-vers", options=p_opts, value="MRS", clearable=False)),
            ctl("Jour de départ", dcc.Dropdown(id="tr-jour", options=[{"label": f"Jour {d}", "value": d}
                                                                       for d in range(7)], value=0, clearable=False)),
            ctl("Météo", dcc.Dropdown(id="tr-meteo", options=[{"label": k, "value": k} for k in met],
                                      value=met_default, clearable=False)),
        ], style=dict(display="flex", gap="16px", flexWrap="wrap")),
            html.Div([
                ctl("Poids de la consommation", wslider("tr-w-conso", 1), "carburant, CO₂, taxe carbone"),
                ctl("Poids de la durée en mer", wslider("tr-w-duree", 0.5), "moins de mer = plus de temps au port"),
                ctl("Poids du confort", wslider("tr-w-confort", 1), "passagers malades (ISO 2631-1)"),
            ], style=dict(display="flex", gap="28px", flexWrap="wrap", marginTop="16px"))),
        dcc.Loading(html.Div(id="tr-body"), type="dot", color=CYAN),
    ])


def trajet_body(store, cmp, ship, de, vers, jour, meteo, poids):
    from fc.comparateur import Comparateur
    if not (ship and de and vers and meteo) or de == vers:
        return None
    df, traces = cmp.variantes(ship, de, vers, int(jour), meteo)
    pname = store.ports["name"].to_dict()
    if not len(df):
        return section("Résultat", html.Div(
            f"Aucune variante possible de {pname.get(de, de)} à {pname.get(vers, vers)} le jour {jour} : trajet trop "
            "long pour l'horaire (plus de 950 milles ou vitesse max dépassée) ou dépassant la fin de la semaine."))
    df, best = Comparateur.evaluer(df, poids)
    model = int(df[df.sure].J_modele.idxmin()) if df.sure.any() else None
    n_ok, n_par = int(df.sure.sum()), int(df.pareto.sum())

    # recommandation
    if best is None:
        reco = html.Div(f"Aucune variante sûre : la houle dépasse partout le seuil du navire "
                        f"({df.seuil.iloc[0]} m). Il faut changer de jour ou d'escale.", className="hero-headline")
        b = None
    else:
        b = df.loc[best]
        reco = kpi_row(
            card("Recommandation", b.route, f"départ {b.depart}, arrivée {b.arrivee}", accent=ORANGE),
            card("Consommation", f"{b.carburant_t:.1f} t", f"{fmt(b.cout, '€')} · {b.co2_t:.0f} t CO₂", accent=GOOD),
            card("Durée en mer", f"{b.duree_h:.0f} h", f"vitesse {b.vitesse} {b.v_min}–{b.v_max} kn", accent=CYAN),
            card("Sécurité", f"Hs max {b.hs_max:.1f} m", f"seuil du navire {b.seuil} m", accent=GOOD),
            card("Confort", f"{b.malades:.0f} malades", "norme ISO 2631-1", accent=WARN))

    # nuage consommation / confort
    sc = go.Figure()
    groups = [("Interdite (houle > seuil)", ~df.sure, BAD, "x", 9),
              ("Dominée", df.sure & ~df.pareto, "#5d7a99", "circle", 9),
              ("Front de Pareto", df.pareto, CYAN, "circle", 12)]
    for lab, mask, col, sym, size in groups:
        d = df[mask]
        if not len(d):
            continue
        sc.add_trace(go.Scatter(
            x=d.carburant_t, y=d.malades, mode="markers", name=lab,
            marker=dict(color=col, symbol=sym, size=size, line=dict(width=1, color="#06101c")),
            hovertext=[f"{r.route} · {r.depart} → {r.arrivee}<br>{r.duree_h:.0f} h de mer · vitesse {r.vitesse} "
                       f"{r.v_min}–{r.v_max} kn<br>{r.carburant_t:.1f} t · {r.malades:.0f} malades · Hs max "
                       f"{r.hs_max:.1f} m" for r in d.itertuples()], hoverinfo="text"))
    if b is not None:
        sc.add_trace(go.Scatter(x=[b.carburant_t], y=[b.malades], mode="markers", name="Recommandée",
                                marker=dict(color=ORANGE, symbol="star", size=22, line=dict(width=1.5, color=INK))))
    if model is not None and model != best:
        mm = df.loc[model]
        sc.add_trace(go.Scatter(x=[mm.carburant_t], y=[mm.malades], mode="markers", name="Choix du modèle de flotte",
                                marker=dict(color="rgba(0,0,0,0)", symbol="diamond", size=20,
                                            line=dict(width=2, color=INK))))
    base_layout(sc, h=420, title=dict(text="Consommation contre confort (une variante = un point)", x=0.01),
                legend=dict(orientation="h", y=-0.2, font=dict(size=11)))
    sc.update_xaxes(title="carburant (t)")
    sc.update_yaxes(title="passagers malades")

    # carte des routes
    mp = go.Figure()
    _, waves = cmp._load(meteo)
    lats = [v for R in traces.values() for v in R["lat"]]
    lons = [v for R in traces.values() for v in R["lon"]]
    la0, la1, lo0, lo1 = min(lats) - 1.2, max(lats) + 1.2, min(lons) - 1.6, max(lons) + 1.6
    # la carte garde les proportions : on élargit la fenêtre pour qu'elle remplisse le cadre (≈ 1,9 : 1)
    cx, cy = (lo0 + lo1) / 2, (la0 + la1) / 2
    half_w = max((lo1 - lo0) / 2, 1.27 * (la1 - la0) / 2 * 1.9)
    half_h = half_w / (1.27 * 1.9)
    lo0, lo1, la0, la1 = cx - half_w, cx + half_w, cy - half_h, cy + half_h
    t_mid = 24 * int(jour) + 19 + (b.duree_h / 2 if b is not None else 7)
    w = cmp._waves[meteo]
    gla, glo = np.arange(la0, la1, 0.1), np.arange(lo0, lo1, 0.1)
    LA, LO = np.meshgrid(gla, glo, indexing="ij")
    lla, llo, land = store.land_grid()
    hs = w.hs(LA, LO, np.full(LA.shape, t_mid))
    try:
        from global_land_mask import globe
        hs = np.where(globe.is_land(LA, LO), np.nan, hs)
    except Exception:
        pass
    mp.add_trace(go.Heatmap(x=glo, y=gla, z=hs, zmin=0, zmax=6, colorscale=SEA_SCALE, hoverongaps=False,
                            colorbar=dict(title="Hs (m)", thickness=12, len=0.7, outlinewidth=0),
                            hovertemplate="Hs %{z:.1f} m<extra></extra>"))
    mp.add_trace(go.Heatmap(x=llo, y=lla, z=land, colorscale=[[0, "#1a2a3d"], [1, "#1a2a3d"]],
                            showscale=False, hoverinfo="skip"))
    best_r = None if b is None else int(b.route_id)
    for r, R in traces.items():
        sub = df[df.route_id == r]
        if r == best_r:
            continue
        safe = bool(sub.sure.any())
        mp.add_trace(go.Scatter(x=R["lon"], y=R["lat"], mode="lines",
                                name=f"{R.get('kind', 'route')} ({R['length_nm']:.0f} milles)" + ("" if safe else " · interdite"),
                                line=dict(width=2.5, color="#8fa8c4" if safe else BAD, dash="solid" if safe else "dot"),
                                hoverinfo="name"))
    if best_r is not None:
        R = traces[best_r]
        mp.add_trace(go.Scatter(x=R["lon"], y=R["lat"], mode="lines",
                                name=f"Recommandée : {R.get('kind', 'route')} ({R['length_nm']:.0f} milles)",
                                line=dict(width=5, color=ORANGE), hoverinfo="name"))
    P = store.ports.loc[[de, vers]]
    mp.add_trace(go.Scatter(x=P.lon, y=P.lat, mode="markers+text", text=P.name, textposition="top right",
                            textfont=dict(size=12, color=INK), marker=dict(size=9, color=INK), showlegend=False,
                            hoverinfo="skip"))
    base_layout(mp, h=420, title=dict(text=f"Routes candidates, houle au milieu du trajet ({meteo})", x=0.01),
                legend=dict(orientation="h", y=-0.12, font=dict(size=11)))
    mp.update_xaxes(range=[lo0, lo1], showgrid=False, zeroline=False, ticksuffix="°")
    mp.update_yaxes(range=[la0, la1], showgrid=False, zeroline=False, scaleanchor="x", scaleratio=1.27, ticksuffix="°")
    mp.update_layout(plot_bgcolor="#06101c")

    # tableau
    t = df.copy()
    t["Statut"] = np.where(~t.sure, "interdite", np.where(t.pareto, "Pareto", "dominée"))
    if best is not None:
        t.loc[best, "Statut"] = "★ recommandée"
    t = t.sort_values(["sure", "score"], ascending=[False, True])
    t = pd.DataFrame({
        "Statut": t.Statut, "Route": t.route, "Départ": t.depart, "Arrivée": t.arrivee,
        "Durée en mer (h)": t.duree_h, "Vitesse": t.vitesse + " " + t.v_min.astype(str) + "–" + t.v_max.astype(str) + " kn",
        "Carburant (t)": t.carburant_t, "Coût (€)": t.cout.map(lambda x: fmt(x, "€")),
        "Hs max (m)": t.hs_max, "Malades": t.malades, "Score": t.score.round(2)})
    head = (f"{len(df)} variantes comparées de {pname.get(de, de)} à {pname.get(vers, vers)}, jour {jour} : "
            f"{n_ok} sûres, {n_par} sur le front de Pareto.")
    if model is not None and model != best:
        head += " Le losange montre le choix du modèle de flotte (coût + poids du mal de mer), qui ignore la durée."
    return html.Div([
        section("Meilleur compromis", reco, note=head),
        html.Div([html.Div(dcc.Graph(figure=sc, config=dict(displayModeBar=False)), className="card-panel",
                           style=dict(flex="1", minWidth="420px")),
                  html.Div(dcc.Graph(figure=mp, config=dict(displayModeBar=False)), className="card-panel",
                           style=dict(flex="1.2", minWidth="460px"))],
                 style=dict(display="flex", gap="20px", flexWrap="wrap")),
        section("Toutes les variantes", table(t, page_size=12),
                note="Score = moyenne pondérée des critères ramenés entre 0 (meilleure variante) et 1 (pire). "
                     "Une variante interdite n'a pas de score : la sécurité n'est pas négociable."),
    ])

if __name__ == "__main__":
    main()
