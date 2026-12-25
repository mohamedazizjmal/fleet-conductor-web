"""Scénario du jour : planifier la semaine qui commence aujourd'hui avec la PRÉVISION de vagues réelle.

    python tools/scenario_du_jour.py                  # semaine qui commence aujourd'hui
    python tools/scenario_du_jour.py --date 2026-12-14
    python tools/scenario_du_jour.py --forcer         # retélécharger et recalculer

1. Télécharge la prévision de vagues des 8 prochains jours (Open-Meteo Marine, gratuit, sans compte)
   dans data/meteo/prevision_<date>.npz (~5 min ; reprise automatique si interrompu).
2. Lance run.py avec cette météo : routes, trajets et plan optimal de la flotte (~3 min).
3. Le scénario apparaît dans le tableau de bord : « Aujourd'hui · semaine du ... ».
   Enregistre aussi la houle sur la grille de la carte (results/<scénario>/houle_carte.npz, ~1 Mo) :
   c'est elle que la carte du site en ligne affiche.
4. Nettoyage : garde les résultats des 7 derniers jours ; supprime les gros fichiers (prévision
   téléchargée, cache des routes) des jours passés.
Si le plan du jour existe déjà, la commande ne refait rien (sauf --forcer).
Le tableau de bord lancé avec --auto-jour appelle cette commande tout seul chaque jour.
"""
import argparse
import datetime as dt
import glob
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(ROOT)
GARDER_JOURS = 7


def _date_of(path, prefix):
    base = os.path.basename(path)
    try:
        return dt.date.fromisoformat(base[len(prefix):len(prefix) + 10])
    except ValueError:
        return None


def nettoyer(results, today):
    for d in glob.glob(os.path.join(results, "reel_prevision_*")):           # résultats : 7 jours
        day = _date_of(d, "reel_prevision_")
        if day and (today - day).days >= GARDER_JOURS:
            shutil.rmtree(d, ignore_errors=True)
    for f in glob.glob(os.path.join(results, "cache_prevision_*.pkl")):       # caches (40 Mo) : jour courant
        day = _date_of(f, "cache_prevision_")
        if day and day < today:
            os.remove(f)
    for f in glob.glob(os.path.join("data", "meteo", "prevision_*.npz")):     # prévisions : jour courant
        day = _date_of(f, "prevision_")
        if day and day < today and ".partial." not in f:
            os.remove(f)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--date", default=dt.date.today().isoformat(), help="jour 0 de la croisière (AAAA-MM-JJ)")
    ap.add_argument("--forcer", action="store_true", help="retélécharger et recalculer")
    ap.add_argument("--results", default="results")
    a = ap.parse_args()
    meteo = os.path.join("data", "meteo", f"prevision_{a.date}.npz")
    done = os.path.join(a.results, f"reel_prevision_{a.date}", "resultats.json")

    dossier = os.path.dirname(done)
    houle = os.path.join(dossier, "houle_carte.npz")

    def telecharger():
        print(f"1/2  Téléchargement de la prévision de vagues ({a.date} + 7 jours, Open-Meteo)…", flush=True)
        r = subprocess.run([sys.executable, os.path.join("tools", "download_openmeteo.py"),
                            "--start", a.date, "--days", "8", "--out", meteo])
        if r.returncode != 0 or not os.path.exists(meteo):
            sys.exit("Échec du téléchargement. Vérifiez la connexion Internet, puis relancez la même "
                     "commande : elle reprend là où elle s'est arrêtée.")

    if os.path.exists(done) and not a.forcer:
        print(f"Le plan du {a.date} existe déjà ({done}). Rien à recalculer (--forcer pour recalculer).")
        if not os.path.exists(houle):        # plan calculé avant l'ajout de la houle pour la carte en ligne
            if not os.path.exists(meteo):
                telecharger()
    else:
        if a.forcer or not os.path.exists(meteo):
            telecharger()
        else:
            print(f"1/2  Prévision déjà présente : {meteo}")
        print("2/2  Calcul du plan optimal de la semaine (quelques minutes)…", flush=True)
        r = subprocess.run([sys.executable, "run.py", "--weather-file", meteo, "--start", a.date,
                            "--out", a.results])
        if r.returncode != 0:
            sys.exit("Le calcul a échoué : voir le message ci-dessus.")
        print(f"Terminé : scénario « semaine du {dt.date.fromisoformat(a.date).strftime('%d/%m/%Y')} ».")
    if os.path.isdir(dossier) and os.path.exists(meteo) and (a.forcer or not os.path.exists(houle)):
        # houle sur la grille de la carte (~1 Mo) : la prévision brute n'est pas publiée en ligne
        sys.path.insert(0, ROOT)
        from fc.houle_carte import ecrire
        print(f"Houle pour la carte : {ecrire(dossier, meteo, a.date)}")
    nettoyer(a.results, dt.date.fromisoformat(a.date))


if __name__ == "__main__":
    main()
