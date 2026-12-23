"""Outils Neo4j pour Fleet Conductor (base locale Docker/Desktop, ou base en ligne Neo4j Aura).

    python tools/neo4j_tools.py load       # crée le graphe à partir de data/import.cypher et des CSV de data/
    python tools/neo4j_tools.py writeback  # efface les anciens plans puis réécrit ceux de results/*/writeback.cypher
    python tools/neo4j_tools.py check      # compte les nœuds et relations

Connexion, par ordre de priorité :
  1. --aura FICHIER   le fichier d'identifiants téléchargé à la création de l'instance Aura
                      (lignes NEO4J_URI=..., NEO4J_USERNAME=..., NEO4J_PASSWORD=...)
  2. --uri / --user / --password
  3. variables d'environnement NEO4J_URI, NEO4J_USER (ou NEO4J_USERNAME), NEO4J_PASSWORD
  4. sinon la base locale du docker-compose : bolt://localhost:7687, neo4j / fleetconductor

Les CSV sont envoyés par le programme (UNWIND $rows) au lieu de LOAD CSV 'file:///…' : il n'y a plus besoin de
les copier dans le dossier import/ de Neo4j, et le chargement fonctionne aussi avec Neo4j Aura.
"""
import argparse
import csv
import glob
import os
import re
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOAD_CSV = re.compile(r"LOAD CSV WITH HEADERS FROM\s+'file:///([^']+)'\s+AS\s+(\w+)", re.I)
# index pour que les MERGE du writeback restent rapides quand il y a beaucoup de plans
INDEX = ["CREATE INDEX scenario_id IF NOT EXISTS FOR (n:Scenario) ON (n.id)",
         "CREATE INDEX itinerary_id IF NOT EXISTS FOR (n:Itinerary) ON (n.id)",
         "CREATE INDEX leg_id IF NOT EXISTS FOR (n:Leg) ON (n.id)",
         "CREATE INDEX capacity_id IF NOT EXISTS FOR (n:Capacity) ON (n.id)",
         "CREATE INDEX slot_key IF NOT EXISTS FOR (n:Slot) ON (n.scenario, n.port_id, n.day)"]


def statements(path):
    """Découpe un script Cypher en requêtes : retire les commentaires //, coupe sur les ';' de fin de ligne."""
    text = open(path, encoding="utf-8").read()
    lines = [l for l in text.splitlines() if not l.strip().startswith("//")]
    parts = re.split(r";\s*\n", "\n".join(lines) + "\n")
    return [p.strip().rstrip(";") for p in parts if p.strip()]


def read_csv(name):
    """Lignes d'un CSV de data/, comme LOAD CSV : chaînes de caractères, champ vide -> null."""
    with open(os.path.join(ROOT, "data", name), encoding="utf-8", newline="") as f:
        return [{k: (v if v != "" else None) for k, v in r.items()} for r in csv.DictReader(f)]


def inline_csv(q):
    """LOAD CSV ... 'file:///x.csv' AS row  ->  UNWIND $rows AS row, avec les lignes du CSV en paramètre."""
    m = LOAD_CSV.search(q)
    if not m:
        return q, {}
    return LOAD_CSV.sub(f"UNWIND $rows AS {m.group(2)}", q, count=1), {"rows": read_csv(m.group(1))}


def run(drv, stmts, label, db=None, one_tx=False):
    t = time.time()
    with drv.session(database=db) as s:
        if one_tx:   # un writeback = une seule transaction : beaucoup plus rapide vers une base distante
            def work(tx):
                for q in stmts:
                    tx.run(q).consume()
            s.execute_write(work)
        else:
            for q in stmts:
                q, params = inline_csv(q)
                s.run(q, params).consume()
    print(f"{label} : {len(stmts)} requêtes exécutées ({time.time() - t:.1f} s)")


def connexion(a):
    vals = {}
    if a.aura:
        for line in open(a.aura, encoding="utf-8"):
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip()
    env = os.environ
    uri = vals.get("NEO4J_URI") or a.uri or env.get("NEO4J_URI") or "bolt://localhost:7687"
    user = vals.get("NEO4J_USERNAME") or vals.get("NEO4J_USER") or a.user or env.get("NEO4J_USER") \
        or env.get("NEO4J_USERNAME") or "neo4j"
    pwd = vals.get("NEO4J_PASSWORD") or a.password or env.get("NEO4J_PASSWORD") or "fleetconductor"
    db = vals.get("NEO4J_DATABASE") or env.get("NEO4J_DATABASE") or None
    return uri, user, pwd, db


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["load", "writeback", "check"])
    ap.add_argument("--aura", help="fichier d'identifiants Neo4j Aura (.txt téléchargé à la création)")
    ap.add_argument("--uri")
    ap.add_argument("--user")
    ap.add_argument("--password")
    ap.add_argument("--results", default=os.path.join(ROOT, "results"))
    a = ap.parse_args()
    uri, user, pwd, db = connexion(a)
    print(f"Connexion à {uri} (utilisateur {user})")
    from neo4j import GraphDatabase
    drv = GraphDatabase.driver(uri, auth=(user, pwd))
    try:
        drv.verify_connectivity()
    except Exception as e:  # noqa: BLE001
        print(f"Impossible de se connecter : {e}")
        if "databases.neo4j.io" in uri:
            print("Si l'instance Aura est en pause, relancez-la sur console.neo4j.io (bouton Resume), "
                  "attendez qu'elle soit « Running », puis recommencez.")
        sys.exit(1)
    if a.action == "load":
        run(drv, statements(os.path.join(ROOT, "data", "import.cypher")), "import.cypher", db)
    elif a.action == "writeback":
        run(drv, INDEX, "index", db)
        # on efface les plans d'une réécriture précédente, pour ne pas mélanger les escales de deux calculs
        with drv.session(database=db) as s:
            n = s.run("MATCH (n) WHERE n:Scenario OR n:Itinerary OR n:Slot OR n:Leg DETACH DELETE n "
                      "RETURN count(n) AS n").single()["n"]
        print(f"anciens résultats effacés : {n} nœuds")
        for f in sorted(glob.glob(os.path.join(a.results, "*", "writeback.cypher"))):
            run(drv, statements(f), os.path.relpath(f, ROOT), db, one_tx=True)
    with drv.session(database=db) as s:
        nodes = s.run("MATCH (n) RETURN labels(n)[0] AS l, count(*) AS c ORDER BY l").data()
        rels = s.run("MATCH ()-[r]->() RETURN type(r) AS t, count(*) AS c ORDER BY t").data()
    print("Nœuds :", ", ".join(f"{r['l']} {r['c']}" for r in nodes))
    print("Relations :", ", ".join(f"{r['t']} {r['c']}" for r in rels))
    drv.close()


if __name__ == "__main__":
    main()
