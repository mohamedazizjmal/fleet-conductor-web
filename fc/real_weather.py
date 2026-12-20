"""Météo réelle : lecteur commun pour les fichiers Copernicus Marine (NetCDF) et Open-Meteo (NPZ).

Les deux sources sont ramenées au même format en mémoire :
    temps (h depuis t0), latitude, longitude, Hs (m), direction d'où viennent les vagues (deg).
Les cellules à terre (NaN) sont remplies par la valeur de mer la plus proche, pour que les ports
et les détroits, souvent en bordure de grille, aient toujours une valeur.

Interface identique aux scénarios synthétiques : .hs(lat, lon, t) et .direction(lat, lon, t),
avec t en heures depuis le départ de la croisière (jour 0, 0 h UTC).
"""
import os
import numpy as np
from scipy import ndimage
from scipy.interpolate import RegularGridInterpolator


def _fill_nearest(arr):
    """Remplit les NaN (terre) par la valeur valide la plus proche, tranche de temps par tranche."""
    mask = np.isnan(arr[0])
    if not mask.any():
        return arr
    _, (ii, jj) = ndimage.distance_transform_edt(mask, return_indices=True)
    out = arr[:, ii, jj]
    # s'il reste des NaN (valeurs manquantes ponctuelles dans le temps), on les remplace par 0
    return np.nan_to_num(out, nan=0.0)


class GriddedWaves:
    """Vagues sur grille régulière (temps, lat, lon)."""

    def __init__(self, t_hours, lat, lon, hs, wdir, name="reel", t0=None, source=""):
        order_lat = np.argsort(lat)
        lat, hs, wdir = lat[order_lat], hs[:, order_lat, :], wdir[:, order_lat, :]
        self.name, self.t0, self.source = name, t0, source
        self.t, self.lat, self.lon = np.asarray(t_hours, float), np.asarray(lat, float), np.asarray(lon, float)
        hs = _fill_nearest(np.asarray(hs, float))
        ang = np.radians(_fill_nearest(np.asarray(wdir, float)))
        kw = dict(bounds_error=False, fill_value=None)
        grid = (self.t, self.lat, self.lon)
        self._hs = RegularGridInterpolator(grid, hs, **kw)
        self._c = RegularGridInterpolator(grid, np.cos(ang), **kw)
        self._s = RegularGridInterpolator(grid, np.sin(ang), **kw)
        self.hs_max = float(np.nanmax(hs))
        # instant de houle maximale sur la Méditerranée (pour la carte)
        self.t_peak = float(self.t[int(np.argmax(np.nanpercentile(hs.reshape(len(self.t), -1), 99, axis=1)))])

    def _pts(self, lat, lon, t):
        lat, lon, t = np.broadcast_arrays(np.asarray(lat, float), np.asarray(lon, float), np.asarray(t, float))
        t = np.clip(t, self.t[0], self.t[-1])
        return np.stack([t, lat, lon], -1)

    def hs(self, lat, lon, t):
        return np.maximum(self._hs(self._pts(lat, lon, t)), 0.0)

    def direction(self, lat, lon, t):
        p = self._pts(lat, lon, t)
        return (np.degrees(np.arctan2(self._s(p), self._c(p))) + 360) % 360

    def describe(self):
        return (f"{self.source} : {len(self.t)} pas de temps ({self.t[0]:.0f} à {self.t[-1]:.0f} h), "
                f"grille {len(self.lat)} x {len(self.lon)}, Hs max {self.hs_max:.1f} m")


def load_copernicus(path, start=None):
    """Fichier NetCDF Copernicus Marine (variables VHM0 = Hs, VMDR = direction)."""
    import xarray as xr
    ds = xr.open_dataset(path)
    tvals = ds["time"].values
    t0 = np.datetime64(start) if start else tvals[0].astype("datetime64[D]")
    th = (tvals - t0) / np.timedelta64(1, "h")
    lat = ds["latitude"].values
    lon = ds["longitude"].values
    hs = ds["VHM0"].transpose("time", "latitude", "longitude").values
    wd = ds["VMDR"].transpose("time", "latitude", "longitude").values
    return GriddedWaves(th, lat, lon, hs, wd, name=os.path.splitext(os.path.basename(path))[0],
                        t0=str(t0), source="Copernicus Marine")


def load_openmeteo(path, start=None):
    """Fichier NPZ produit par tools/download_openmeteo.py."""
    z = np.load(path, allow_pickle=False)
    times = z["time"].astype("datetime64[h]")
    t0 = np.datetime64(start) if start else times[0].astype("datetime64[D]")
    th = (times - t0) / np.timedelta64(1, "h")
    return GriddedWaves(th, z["lat"], z["lon"], z["hs"], z["dir"],
                        name=os.path.splitext(os.path.basename(path))[0], t0=str(t0), source="Open-Meteo")


def load_waves(spec, start=None):
    """spec = nom d'un scénario synthétique ('calme', 'mistral', 'meltem') ou chemin d'un fichier .nc / .npz."""
    if spec.endswith(".nc"):
        return load_copernicus(spec, start)
    if spec.endswith(".npz"):
        return load_openmeteo(spec, start)
    from .weather import scenario
    return scenario(spec)
