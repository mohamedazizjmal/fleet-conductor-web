"""Télécharge une semaine de vagues réelles depuis l'API Marine d'Open-Meteo (sans compte, sans clé).

    python tools/download_openmeteo.py --start 2025-10-06 --days 8 --out data/meteo/openmeteo_2025-10-06.npz

Une grille de points de mer (0,5 deg par défaut, ~1 200 points) est interrogée par lots de 100
coordonnées ; on récupère wave_height et wave_direction au pas horaire, puis on reconstruit une
grille régulière (NaN à terre) enregistrée en .npz. Usage gratuit réservé au non commercial
(conditions d'Open-Meteo) ; l'historique disponible dépend des modèles de vagues de l'API.

Limites de l'API gratuite : moins de 600 appels par minute, 5 000 par heure, 10 000 par jour, et
CHAQUE POINT d'une requête multi-points compte comme un appel. Le script se cale donc sur ~400
points par minute, attend une minute en cas d'erreur 429, et reprend là où il s'était arrêté
(fichier .partial.npz) si on le relance après une interruption.
"""
import argparse
import json
import os
import time
import urllib.parse
import urllib.request

import numpy as np

API = "https://marine-api.open-meteo.com/v1/marine"


def sea_points(res, lat_min=30.25, lat_max=46.0, lon_min=-5.75, lon_max=36.5):
    from global_land_mask import globe
    lats = np.arange(lat_min, lat_max, res)
    lons = np.arange(lon_min, lon_max, res)
    LON, LAT = np.meshgrid(lons, lats)
    sea = ~globe.is_land(LAT, LON)
    return lats, lons, [(float(LAT[i, j]), float(LON[i, j]), i, j) for i, j in zip(*np.nonzero(sea))]


def build_url(batch, start, end):
    q = dict(latitude=",".join(f"{p[0]:.3f}" for p in batch), longitude=",".join(f"{p[1]:.3f}" for p in batch),
             hourly="wave_height,wave_direction", start_date=start, end_date=end, timezone="GMT")
    return API + "?" + urllib.parse.urlencode(q)


def parse_response(payload, batch, hs, wd, time_index):
    """Remplit les tableaux hs/wd (temps, lat, lon) avec la réponse JSON d'un lot de points."""
    items = payload if isinstance(payload, list) else [payload]
    times = None
    for item, (_, _, i, j) in zip(items, batch):
        h = item.get("hourly", {})
        if times is None:
            times = h["time"]
        for k, ts in enumerate(h["time"]):
            ti = time_index.get(ts)
            if ti is None:
                continue
            v, d = h["wave_height"][k], h["wave_direction"][k]
            hs[ti, i, j] = np.nan if v is None else v
            wd[ti, i, j] = np.nan if d is None else d
    return times


def fetch(url, retries=8):
    import urllib.error
    for k in range(retries):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code == 429 and k < retries - 1:      # limite de débit : on attend que la minute se libère
                wait = 65 * (1 + k // 3)
                print(f"  limite de l'API atteinte (429), pause de {wait} s ...")
                time.sleep(wait)
                continue
            raise
        except Exception as e:                          # coupure réseau : on réessaie
            if k == retries - 1:
                raise
            print(f"  nouvel essai après erreur : {e}")
            time.sleep(10 * (k + 1))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", required=True, help="date du jour 0 de la croisière (AAAA-MM-JJ)")
    ap.add_argument("--days", type=int, default=8)
    ap.add_argument("--res", type=float, default=0.5, help="pas de la grille (deg)")
    ap.add_argument("--batch", type=int, default=100)
    ap.add_argument("--points-per-min", type=int, default=400, help="débit visé (limite gratuite : 600)")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    end = str(np.datetime64(a.start) + np.timedelta64(a.days - 1, "D"))
    lats, lons, pts = sea_points(a.res)
    times = np.arange(np.datetime64(a.start + "T00"), np.datetime64(end + "T23") + 1, np.timedelta64(1, "h"))
    tindex = {str(t)[:16]: k for k, t in enumerate(times.astype("datetime64[m]"))}
    out = a.out or os.path.join("data", "meteo", f"openmeteo_{a.start}.npz")
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    partial = out.replace(".npz", ".partial.npz")
    hs = np.full((len(times), len(lats), len(lons)), np.nan, dtype="float32")
    wd = np.full_like(hs, np.nan)
    done = 0
    if os.path.exists(partial):                         # reprise après interruption
        z = np.load(partial)
        if z["hs"].shape == hs.shape:
            hs, wd, done = z["hs"], z["dir"], int(z["done"])
            print(f"Reprise : {done} points déjà téléchargés")
    n_req = int(np.ceil(len(pts) / a.batch))
    pause = 60.0 * a.batch / a.points_per_min
    print(f"{len(pts)} points de mer, {len(times)} heures, {n_req} requêtes "
          f"(environ {n_req * pause / 60:.0f} min pour rester sous la limite de l'API)")
    for b in range(done, len(pts), a.batch):
        t_req = time.time()
        batch = pts[b:b + a.batch]
        parse_response(fetch(build_url(batch, a.start, end)), batch, hs, wd, tindex)
        done = min(b + a.batch, len(pts))
        np.savez(partial, hs=hs, dir=wd, done=done)
        print(f"  {done}/{len(pts)}")
        if done < len(pts):
            time.sleep(max(0.0, pause - (time.time() - t_req)))
    np.savez_compressed(out, time=times.astype("datetime64[h]").astype(str), lat=lats, lon=lons, hs=hs, dir=wd)
    if os.path.exists(partial):
        os.remove(partial)
    sea_i = tuple(np.array([(p[2], p[3]) for p in pts]).T)
    miss = np.isnan(hs[:, sea_i[0], sea_i[1]]).mean() * 100
    print(f"Écrit : {out}, Hs max {np.nanmax(hs):.1f} m, {miss:.1f} % de valeurs manquantes sur les points de mer")
    print(f"Ensuite : python run.py --weather-file {out} --start {a.start}")


if __name__ == "__main__":
    main()
