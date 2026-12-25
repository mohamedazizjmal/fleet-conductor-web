"""Houle « prête pour la carte » d'un scénario : results/<scénario>/houle_carte.npz (~1 Mo).

Le fichier de prévision complet (data/meteo/prevision_<date>.npz) n'est pas mis en ligne. Pour que la carte du site
affiche quand même la houle du scénario du jour, on enregistre à côté de ses résultats la hauteur des vagues sur
la grille de la carte (0,25°), toutes les 3 heures de la semaine (curseur de la carte : pas de 3 h, 0 à 168 h).

    python -m fc.houle_carte results/reel_prevision_2026-12-25 data/meteo/prevision_2026-12-25.npz --start 2026-12-25
"""
import argparse
import os

import numpy as np

NOM = "houle_carte.npz"
RES, PAS_H, T_MAX = 0.25, 3, 168


def grille(res=RES):
    lats = np.arange(30 + res / 2, 46.2, res)
    lons = np.arange(-6 + res / 2, 36.5, res)
    return lats, lons


def ecrire(dossier, meteo, start=None):
    from global_land_mask import globe
    from fc.real_weather import load_waves
    lats, lons = grille()
    LON, LAT = np.meshgrid(lons, lats)
    mer = ~globe.is_land(LAT, LON)
    w = load_waves(meteo, start)
    ts = np.arange(0, T_MAX + 1, PAS_H)
    hs = np.full((len(ts),) + LAT.shape, np.nan, dtype=np.float16)
    for k, t in enumerate(ts):
        hs[k][mer] = np.asarray(w.hs(LAT, LON, float(t)), dtype=float)[mer]
    path = os.path.join(dossier, NOM)
    np.savez_compressed(path, lats=lats, lons=lons, t=ts, hs=hs)
    return path


def lire(dossier, t):
    """(lats, lons, hs au temps le plus proche) ou None si le scénario n'a pas de houle enregistrée."""
    path = os.path.join(dossier, NOM)
    if not os.path.exists(path):
        return None
    with np.load(path) as z:
        k = int(np.argmin(np.abs(z["t"] - float(t))))
        return z["lats"], z["lons"], z["hs"][k].astype(float)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("dossier")
    ap.add_argument("meteo")
    ap.add_argument("--start")
    a = ap.parse_args()
    print(ecrire(a.dossier, a.meteo, a.start))
