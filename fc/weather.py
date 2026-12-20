"""Champs de vagues : Hs (m) et direction d'où viennent les vagues (deg), en fonction de (lat, lon, t).

Scénarios SYNTHÉTIQUES pour les tests et les démonstrations. Pour la météo réelle, voir
fc/real_weather.py (même interface .hs / .direction).
"""
import numpy as np


class SyntheticWaves:
    """Mer de fond + tempêtes gaussiennes dans l'espace, en cloche dans le temps."""

    def __init__(self, name, base=0.7, base_dir=300.0, storms=()):
        self.name, self.base, self.base_dir, self.storms = name, base, base_dir, list(storms)

    def _storm_terms(self, lat, lon, t):
        terms = []
        for s in self.storms:
            sp = np.exp(-((lat - s["lat"]) / s["slat"]) ** 2 - ((lon - s["lon"]) / s["slon"]) ** 2)
            tt = np.clip((t - s["t0"]) / (s["t1"] - s["t0"]), 0, 1)
            env = np.sin(np.pi * tt) ** 2
            terms.append((s["peak"] * sp * env, s["dir"]))
        return terms

    def hs(self, lat, lon, t):
        lat, lon, t = np.broadcast_arrays(lat, lon, t)
        h = self.base + 0.2 * np.sin(lon / 3.0) * np.cos(lat / 2.0) + 0.15 * np.sin(2 * np.pi * t / 30.0)
        for v, _ in self._storm_terms(lat, lon, t):
            h = h + v
        return np.maximum(h, 0.2)

    def direction(self, lat, lon, t):
        """Direction d'où viennent les vagues, moyenne vectorielle pondérée par l'énergie."""
        lat, lon, t = np.broadcast_arrays(lat, lon, t)
        w0 = np.full(lat.shape, self.base ** 2)
        x = w0 * np.cos(np.radians(self.base_dir))
        y = w0 * np.sin(np.radians(self.base_dir))
        for v, d in self._storm_terms(lat, lon, t):
            x = x + v ** 2 * np.cos(np.radians(d))
            y = y + v ** 2 * np.sin(np.radians(d))
        return (np.degrees(np.arctan2(y, x)) + 360) % 360


def scenario(name: str) -> SyntheticWaves:
    """Scénarios de la section 9.3 (t en heures depuis le départ, jour 0 à 0 h)."""
    if name == "calme":
        # semaine de juillet : mer belle, meltem modéré en mer Égée
        return SyntheticWaves("calme", base=0.6, base_dir=310, storms=[
            dict(lat=37.5, lon=25.5, slat=1.6, slon=1.8, peak=1.4, dir=0, t0=-24, t1=200)])
    if name == "mistral":
        # coup de mistral sur le golfe du Lion de J0 à J3 (pic vers J1 soir), houle jusqu'aux Baléares,
        # à la Corse et à la Sardaigne : il frappe les départs de Barcelone, Marseille et Gênes
        return SyntheticWaves("mistral", base=0.7, base_dir=310, storms=[
            dict(lat=42.2, lon=4.8, slat=1.2, slon=2.0, peak=5.8, dir=320, t0=6, t1=78),
            dict(lat=40.6, lon=5.5, slat=1.5, slon=2.6, peak=3.6, dir=315, t0=12, t1=84),
            dict(lat=42.6, lon=8.0, slat=1.0, slon=1.2, peak=2.6, dir=300, t0=12, t1=84),
            dict(lat=37.5, lon=25.5, slat=1.6, slon=1.8, peak=1.4, dir=0, t0=-24, t1=200)])
    if name == "meltem":
        # meltem fort sur la mer Égée toute la semaine
        return SyntheticWaves("meltem", base=0.6, base_dir=310, storms=[
            dict(lat=37.6, lon=25.3, slat=1.7, slon=2.0, peak=3.6, dir=5, t0=-12, t1=190)])
    raise ValueError(name)


# Les vraies données (Copernicus Marine, Open-Meteo) sont lues par fc/real_weather.py.
