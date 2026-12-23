"""Onglet « Graphe Neo4j » : le graphe de connaissances, interactif, sans serveur Neo4j (fonctionne en ligne).

Le graphe vient de fc/graphe.py : mêmes règles que data/import.cypher + rejeu du writeback.cypher du scénario.
Chaque vue affiche aussi la requête Cypher qui donne le même résultat dans Neo4j Browser.
"""
import dash_cytoscape as cyto
from dash import dcc, html, Input, Output, State, dash_table

from fc import graphe as G

INK, QUIET, CYAN = "#e6f1ff", "#8fa8c4", "#00e5ff"

VUES = [
    ("schema", "① Schéma du graphe (modèle de données)"),
    ("navire", "② Un navire et ses contraintes"),
    ("plan", "③ Plan optimal d'un navire (résultat réécrit dans le graphe)"),
    ("port", "④ Un port : zones, réglementations, capacités"),
    ("congestion", "⑤ Créneaux saturés (contraintes actives du problème maître)"),
    ("complet", "⑥ Graphe de connaissances complet"),
]
EXPLICATIONS = dict(
    schema="Les types de nœuds (avec leur nombre) et les types de relations du graphe. "
           "C'est le modèle de données : tout ce que l'optimisation lit vient de ces nœuds.",
    navire="Le navire et tout ce qui le contraint : ports où il peut accoster (à quai ou au mouillage), carburants "
           "autorisés, armateur, port d'attache, réglementations. Ces relations deviennent les contraintes du modèle.",
    plan="Le plan calculé par la génération de colonnes est réécrit dans Neo4j : le scénario contient un itinéraire "
         "par navire, qui fait escale (CALLS_AT, jour et horaires) dans des ports et enchaîne des trajets (Leg) "
         "qui traversent des zones météo et réglementaires.",
    port="Un port et son contexte : bassin, zone météo, zones réglementaires, réglementations (ETS, FuelEU…), "
         "capacités (quais, quotas) et navires compatibles ou en escale dans le scénario choisi.",
    congestion="Les créneaux (port, jour, heure) où une capacité est saturée dans le plan optimal. Leur prix est la "
               "variable duale de la contrainte de capacité dans le problème maître : le « prix de congestion ».",
    complet="Tout le graphe de connaissances (sans les résultats). Choisissez les types de relations à afficher ; "
            "glissez les nœuds, zoomez à la molette, cliquez un nœud pour voir ses propriétés.",
)
REL_DEFAUT = ["OPERATES", "HOMEPORT", "CAN_BURN", "DEPLOYED_IN", "IN_BASIN", "IN_WEATHER_ZONE", "IN_REG_ZONE"]
REL_STATIQUES = ["OPERATES", "HOMEPORT", "CAN_BURN", "DEPLOYED_IN", "IN_BASIN", "IN_WEATHER_ZONE", "IN_REG_ZONE",
                 "SUBJECT_TO", "APPLIES_TO", "COMPATIBLE_WITH", "HAS_CAPACITY"]


def _style():
    st = [
        dict(selector="node", style={"label": "data(caption)", "color": INK, "font-size": 11, "font-family": "Rajdhani, sans-serif",
                                     "text-valign": "bottom", "text-margin-y": 4, "text-outline-color": "#06101d",
                                     "text-outline-width": 2, "width": 30, "height": 30, "border-width": 2,
                                     "border-color": "#06101d", "text-wrap": "wrap", "text-max-width": 110}),
        dict(selector="edge", style={"curve-style": "bezier", "target-arrow-shape": "triangle", "arrow-scale": 0.9,
                                     "width": 1.4, "line-color": "#35577a", "target-arrow-color": "#35577a",
                                     "label": "data(caption)", "font-size": 8, "color": QUIET, "text-rotation": "autorotate",
                                     "text-background-color": "#0a1626", "text-background-opacity": 0.85,
                                     "text-background-padding": 1}),
        dict(selector="edge.fort", style={"width": 2.6, "line-color": "#00e676", "target-arrow-color": "#00e676", "color": "#b9f6ca"}),
        dict(selector="edge.mouillage", style={"line-style": "dashed"}),
        dict(selector="node.meta", style={"width": "mapData(n, 1, 240, 40, 90)", "height": "mapData(n, 1, 240, 40, 90)",
                                          "text-valign": "center", "text-margin-y": 0, "font-size": 12, "font-weight": 700}),
        dict(selector=":selected", style={"border-color": "#ffffff", "border-width": 4, "line-color": "#ffffff",
                                          "target-arrow-color": "#ffffff"}),
    ]
    for lab, col in G.COULEURS.items():
        st.append(dict(selector=f'node[type = "{lab}"]', style={"background-color": col}))
    st += [dict(selector='node[type = "Ship"]', style={"width": 46, "height": 46, "font-size": 13, "font-weight": 700}),
           dict(selector='node[type = "Port"]', style={"width": 36, "height": 36}),
           dict(selector='node[type = "Scenario"]', style={"width": 50, "height": 50, "shape": "star"}),
           dict(selector='node[type = "Slot"]', style={"shape": "diamond"})]
    return st


def _edge_caption(t, p):
    if t == "CALLS_AT":
        return f"CALLS_AT · J{p.get('day')} {p.get('arrival', '')}h–{p.get('departure', '')}h"
    if t == "CROSSES" and "distance_nm" in p:
        return f"CROSSES · {p['distance_nm']:.0f} nm"
    if t == "COMPATIBLE_WITH":
        return f"COMPATIBLE · {p.get('mode', '')}"
    if t == "HAS_LEG":
        return f"HAS_LEG #{p.get('order')}"
    return t


def _elements(g, ids, edges, highlight=()):
    els = []
    for nid in ids:
        n = g.nodes[nid]
        cap = G.nom(g, nid)
        if n["label"] == "Slot" and "congestion_price" in n["props"]:
            cap += f"\n{n['props']['congestion_price']:,.0f} €".replace(",", " ")
        els.append(dict(data=dict(id=nid, caption=cap, type=n["label"])))
    for (a, t, b, _k), p in edges:
        cls = []
        if t in highlight:
            cls.append("fort")
        if p.get("mode") == "mouillage":
            cls.append("mouillage")
        els.append(dict(data=dict(id=f"{a}|{t}|{b}|{_k}", source=a, target=b, caption=_edge_caption(t, p), type=t,
                                  props={k: v for k, v in p.items()}), classes=" ".join(cls)))
    return els


def vue(g, kind, ship="S1", port="NAP", scenario="calme", rels=None, legs=True):
    """Renvoie (éléments cytoscape, requête Cypher, disposition)."""
    if kind == "schema":
        nc, ec = G.schema(g)
        els = [dict(data=dict(id=l, caption=f"{l}\n{n}", type=l, n=n), classes="meta") for l, n in nc.items()]
        for i, ((a, t, b), n) in enumerate(sorted(ec.items())):
            els.append(dict(data=dict(id=f"schema|{a}|{t}|{b}", source=a, target=b, caption=f"{t} ({n})", type=t, props=dict(nombre=n))))
        return els, "CALL db.schema.visualization()", "cose"
    if kind == "navire":
        s = f"Ship:{ship}"
        ids = {s} | {n for n in G.voisins(g, s) if g.nodes[n]["label"] not in ("Itinerary",)}
        ids, edges = sous_graphe(g, ids, lambda k: s in (k[0], k[2]))
        return (_elements(g, ids, edges, highlight=("CAN_BURN", "HOMEPORT")),
                f"MATCH (s:Ship {{ship_id: '{ship}'}})-[r]-(n)\nWHERE NOT n:Itinerary\nRETURN s, r, n", "concentric")
    if kind == "plan":
        its = [nid for nid, n in g.nodes.items() if n["label"] == "Itinerary"
               and (ship == "ALL" or n["props"].get("ship_id") == ship)]
        if not its:
            return [], "// aucun plan réécrit pour ce scénario", "cose"
        ids = {f"Scenario:{scenario}"} | set(its)
        for it in its:
            ids |= G.voisins(g, it, ("FOR_SHIP", "CALLS_AT"))
            if legs:
                lg = G.voisins(g, it, ("HAS_LEG",))
                ids |= lg
                for l in lg:
                    ids |= {z for z in G.voisins(g, l, ("CROSSES",)) if g.nodes[z]["label"] == "WeatherZone"}
        keep = {"CONTAINS", "FOR_SHIP", "CALLS_AT", "HAS_LEG", "CROSSES", "DEPARTS_FROM", "ARRIVES_AT"}
        ids, edges = sous_graphe(g, ids, lambda k: k[1] in keep)
        filt = "" if ship == "ALL" else f" {{ship_id: '{ship}'}}"
        cy = (f"MATCH (sc:Scenario {{id: '{scenario}'}})-[:CONTAINS]->(it:Itinerary)-[:FOR_SHIP]->(s:Ship{filt})\n"
              "MATCH (it)-[c:CALLS_AT]->(p:Port)\n")
        if legs:
            cy += "OPTIONAL MATCH (it)-[h:HAS_LEG]->(lg:Leg)-[x:CROSSES]->(z:WeatherZone)\n"
        cy += "RETURN *"
        return _elements(g, ids, edges, highlight=("CALLS_AT",)), cy, "cose"
    if kind == "port":
        p = f"Port:{port}"
        ids = {p} | G.voisins(g, p)
        regs = {n for n in ids if g.nodes[n]["label"] == "Regulation"}
        ids, edges = sous_graphe(g, ids, lambda k: p in (k[0], k[2]) or k[1] in ("FOR_SHIP", "SATURATES") or
                                 (k[1] == "SUBJECT_TO" and k[2] in regs))
        return (_elements(g, ids, edges, highlight=("CALLS_AT", "HAS_CAPACITY")),
                f"MATCH (p:Port {{port_id: '{port}'}})-[r]-(n)\nRETURN p, r, n", "concentric")
    if kind == "congestion":
        sl = [nid for nid, n in g.nodes.items() if n["label"] == "Slot"]
        ids = set(sl)
        for s in sl:
            ids |= G.voisins(g, s, ("AT", "SATURATES"))
        ids, edges = sous_graphe(g, ids, lambda k: k[1] in ("AT", "SATURATES", "HAS_CAPACITY"))
        return (_elements(g, ids, edges, highlight=("SATURATES",)),
                f"MATCH (sl:Slot {{scenario: '{scenario}'}})-[a:AT]->(p:Port)\n"
                "OPTIONAL MATCH (sl)-[s:SATURATES]->(k:Capacity)\nRETURN sl, a, p, s, k", "cose")
    rels = rels or REL_DEFAUT
    ids = {nid for nid, n in g.nodes.items() if n["label"] not in ("Scenario", "Itinerary", "Leg", "Slot")}
    if "HAS_CAPACITY" not in rels:
        ids = {i for i in ids if g.nodes[i]["label"] != "Capacity"}
    if "SUBJECT_TO" not in rels and "APPLIES_TO" not in rels:
        ids = {i for i in ids if g.nodes[i]["label"] != "Regulation"}
    ids, edges = sous_graphe(g, ids, lambda k: k[1] in rels)
    liste = ", ".join(f"'{r}'" for r in rels)
    return (_elements(g, ids, edges), f"MATCH (n)-[r]->(m)\nWHERE type(r) IN [{liste}]\nRETURN n, r, m", "cose")


sous_graphe = G.sous_graphe


def graphe_tab(store, scenario, hero, section):
    g = G.graphe_scenario(store.dir, scenario)
    nc, ec = G.comptes(g)
    ships = [{"label": f"{s} · {r['name']}", "value": s} for s, r in store.ships.iterrows()]
    ports = [{"label": f"{p} · {r['name']}", "value": p} for p, r in store.ports.iterrows()]
    legend = html.Div([html.Span([html.Span(className="g-dot", style={"background": c}), f"{lab} · {G.LEGENDE[lab]}"],
                                 className="g-leg") for lab, c in G.COULEURS.items()], className="g-legend")

    def ctl(label, comp, id_=None):
        kw = dict(id=id_) if id_ else {}
        return html.Div([html.Div(label, className="side-label", style=dict(margin="0 0 4px")), comp],
                        style=dict(flex="1", minWidth="200px"), **kw)

    return html.Div([
        hero("Graphe de connaissances Neo4j",
             "Toutes les données du problème sont stockées dans un graphe Neo4j, et le plan optimal y est réécrit. "
             "Ce graphe est affiché ici tel qu'il est dans la base, de façon interactive.",
             [(f"{sum(nc.values())}", "nœuds (avec le plan du scénario choisi)"),
              (f"{sum(ec.values())}", "relations"),
              (f"{len(nc)}", "types de nœuds"), (f"{len(ec)}", "types de relations")]),
        section("Que voulez-vous voir ?", html.Div([
            ctl("Vue", dcc.Dropdown(id="g-vue", options=[{"label": l, "value": v} for v, l in VUES], value="schema",
                                    clearable=False), ),
            ctl("Navire", dcc.Dropdown(id="g-ship", options=ships + [{"label": "Toute la flotte", "value": "ALL"}],
                                       value="S1", clearable=False), id_="g-ship-box"),
            ctl("Port", dcc.Dropdown(id="g-port", options=ports, value="NAP", clearable=False), id_="g-port-box"),
        ], style=dict(display="flex", gap="16px", flexWrap="wrap")),
            html.Div(dcc.Checklist(id="g-legs", options=[{"label": " afficher les trajets (Leg) et les zones météo traversées",
                                                          "value": "legs"}], value=["legs"]), id="g-legs-box",
                     style=dict(marginTop="10px")),
            html.Div(dcc.Checklist(id="g-rels", options=[{"label": f" {r}", "value": r} for r in REL_STATIQUES],
                                   value=REL_DEFAUT, inline=True, inputStyle=dict(marginLeft="12px")),
                     id="g-rels-box", style=dict(marginTop="10px")),
            html.Div(id="g-explain", className="panel-note", style=dict(marginTop="10px"))),
        html.Div([
            html.Div([
                cyto.Cytoscape(id="g-cy", elements=[], layout=dict(name="cose"), stylesheet=_style(),
                               style=dict(width="100%", height="640px", background="#06101d", borderRadius="12px",
                                          border="1px solid rgba(0,229,255,.25)"),
                               minZoom=0.15, maxZoom=3, wheelSensitivity=0.25),
                legend,
            ], style=dict(flex="3", minWidth="420px")),
            html.Div([
                html.Div("Propriétés", className="side-label", style=dict(margin="0 0 6px")),
                html.Div("Cliquez un nœud ou une relation.", id="g-props", className="panel-note"),
                html.Div("Requête Cypher équivalente (Neo4j Browser)", className="side-label", style=dict(margin="18px 0 6px")),
                html.Pre(id="g-cypher", className="cypher"),
                html.Div(id="g-count", className="panel-note"),
            ], className="card-panel", style=dict(flex="1", minWidth="280px", margin="0")),
        ], style=dict(display="flex", gap="16px", flexWrap="wrap", alignItems="flex-start")),
        html.Div("Le graphe est reconstruit avec les mêmes fichiers et les mêmes règles que la base Neo4j "
                 "(data/import.cypher, puis le writeback.cypher du scénario choisi dans le menu de gauche).",
                 className="panel-note", style=dict(marginTop="10px")),
    ])


def register(app, store):
    @app.callback(Output("g-cy", "elements"), Output("g-cy", "layout"), Output("g-cypher", "children"),
                  Output("g-explain", "children"), Output("g-count", "children"),
                  Output("g-ship-box", "style"), Output("g-port-box", "style"), Output("g-legs-box", "style"),
                  Output("g-rels-box", "style"), Output("g-props", "children", allow_duplicate=True),
                  Input("g-vue", "value"), Input("g-ship", "value"), Input("g-port", "value"),
                  Input("g-legs", "value"), Input("g-rels", "value"), State("scenario", "value"),
                  prevent_initial_call="initial_duplicate")
    def maj(kind, ship, port, legs, rels, scenario):
        g = G.graphe_scenario(store.dir, scenario)
        if kind == "navire" and ship == "ALL":
            ship = "S1"
        els, cy, lay = vue(g, kind, ship=ship, port=port, scenario=scenario, rels=rels, legs=bool(legs))
        n_n = sum(1 for e in els if "source" not in e["data"])
        show, hide = dict(flex="1", minWidth="200px"), dict(display="none")
        layout = dict(name=lay, animate=False, nodeRepulsion=9000, idealEdgeLength=90, padding=30,
                      minNodeSpacing=40, componentSpacing=80)
        if lay == "concentric":
            layout.update(spacingFactor=0.8, minNodeSpacing=12, avoidOverlap=True)
        return (els, layout, cy, EXPLICATIONS[kind], f"{n_n} nœuds · {len(els) - n_n} relations affichés",
                show if kind in ("navire", "plan") else hide, show if kind == "port" else hide,
                dict(marginTop="10px") if kind == "plan" else hide,
                dict(marginTop="10px") if kind == "complet" else hide,
                "Cliquez un nœud ou une relation.")

    @app.callback(Output("g-props", "children"), Input("g-cy", "tapNodeData"), State("scenario", "value"),
                  State("g-vue", "value"), prevent_initial_call=True)
    def props_node(d, scenario, kind):
        if not d:
            return "Cliquez un nœud ou une relation."
        if kind == "schema":
            return html.Div(f"{d['type']} · {G.LEGENDE.get(d['type'], '')} : {d.get('n')} nœuds")
        g = G.graphe_scenario(store.dir, scenario)
        n = g.nodes.get(d["id"])
        if n is None:
            return "—"
        return _ptable(f":{n['label']}", n["props"])

    @app.callback(Output("g-props", "children", allow_duplicate=True), Input("g-cy", "tapEdgeData"),
                  prevent_initial_call=True)
    def props_edge(d):
        if not d:
            return "Cliquez un nœud ou une relation."
        return _ptable(f"[:{d['type']}]", d.get("props") or {})


def _ptable(title, props):
    rows = [dict(propriété=k, valeur=("oui" if v is True else "non" if v is False else v)) for k, v in props.items()]
    return html.Div([
        html.Div(title, style=dict(color=CYAN, fontWeight=700, fontSize="17px", marginBottom="6px")),
        dash_table.DataTable(data=rows, columns=[{"name": c, "id": c} for c in ("propriété", "valeur")],
                             page_size=14, style_as_list_view=True,
                             style_cell=dict(fontFamily="Rajdhani, sans-serif", fontSize="14px", padding="5px 8px",
                                             textAlign="left", border="none", color=INK, backgroundColor="transparent",
                                             whiteSpace="normal", height="auto", maxWidth="220px"),
                             style_header=dict(background="#0f2740", color=CYAN, fontWeight=700))
        if rows else html.Div("(aucune propriété)", className="panel-note"),
    ])
