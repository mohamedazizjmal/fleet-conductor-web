"""Météo incertaine : ensemble de prévisions autour de la météo de référence.

Une prévision n'est jamais exacte, et son erreur grandit avec l'échéance. On représente
cette incertitude par un ENSEMBLE de K « membres » (comme les prévisions d'ensemble
d'ECMWF ou de Météo-France), chacun étant une réalité plausible :

    Hs_k(x, t) = Hs_ref(x, t + tau_k * t/24) * exp(sigma(t) * xi_k(x) - sigma(t)^2 / 2)

  - sigma(t) = sigma0 + sigma_jour * t/24 : erreur relative sur la hauteur, qui croît avec l'échéance ;
  - xi_k(x)  : champ aléatoire lisse dans l'espace (somme de quelques ondes), de variance 1 ;
  - tau_k    : erreur de calendrier (une tempête arrive plus tôt ou plus tard), en h par jour d'échéance ;
  - le facteur exp(... - sigma²/2) garde la moyenne de Hs égale à la prévision.

Utilisation :
  - en optimisation (cfg.incertitude = True) : chaque trajet est évalué sur les K membres ;
    on minimise le coût ESPÉRÉ et on impose P(Hs > seuil de sécurité) <= alpha
    (contrainte probabiliste, « chance constraint ») ;
  - en évaluation : on tire M autres membres (hors échantillon) pour comparer le plan
    déterministe et le plan stochastique (valeur de la solution stochastique, VSS).
"""
import numpy as np


class PerturbedWaves:
    """Un membre de l'ensemble : même interface que les autres champs de vagues (.hs, .direction)."""

    def __init__(self, base, sigma0, sigma_jour, tau, modes, name="membre"):
        self.base, self.sigma0, self.sigma_jour, self.tau, self.modes = base, sigma0, sigma_jour, tau, modes
        self.name = name

    def _xi(self, lat, lon):
        x = np.zeros(np.shape(lat))
        for kx, ky, ph in self.modes:
            x = x + np.cos(kx * lon + ky * lat + ph)
        return x * np.sqrt(2.0 / len(self.modes))

    def _t(self, t):
        return np.asarray(t, float) + self.tau * np.asarray(t, float) / 24.0

    def hs(self, lat, lon, t):
        lat, lon, t = np.broadcast_arrays(np.asarray(lat, float), np.asarray(lon, float), np.asarray(t, float))
        s = self.sigma0 + self.sigma_jour * np.maximum(t, 0.0) / 24.0
        return self.base.hs(lat, lon, self._t(t)) * np.exp(s * self._xi(lat, lon) - s ** 2 / 2)

    def direction(self, lat, lon, t):
        return self.base.direction(lat, lon, self._t(t))


class ForecastEnsemble:
    def __init__(self, base, k, sigma0=0.08, sigma_jour=0.04, decalage_h_jour=2.0, seed=0, n_modes=6):
        rng = np.random.default_rng(seed)
        self.base = base
        self.members = []
        for m in range(k):
            wl = rng.uniform(3.0, 9.0, n_modes)                 # longueurs d'onde (degrés) : échelle synoptique
            ang = rng.uniform(0, 2 * np.pi, n_modes)
            kk = 2 * np.pi / wl
            modes = list(zip(kk * np.cos(ang), kk * np.sin(ang), rng.uniform(0, 2 * np.pi, n_modes)))
            tau = rng.normal(0.0, decalage_h_jour)
            self.members.append(PerturbedWaves(base, sigma0, sigma_jour, tau, modes, name=f"membre_{m}"))
        self.k = k

    @classmethod
    def from_cfg(cls, base, cfg, k=None, seed=0):
        return cls(base, k or cfg.n_membres, cfg.sigma0, cfg.sigma_jour, cfg.decalage_h_jour, seed=seed)

    def batch(self, lat, lon, t):
        """Hs et direction sur un trajet pour les K membres : tableaux (K, n).
        Un seul appel au champ de référence pour tous les membres (rapide)."""
        lat = np.asarray(lat, float); lon = np.asarray(lon, float); t = np.asarray(t, float)
        n = len(lat)
        T = np.concatenate([m._t(t) for m in self.members])
        LA = np.tile(lat, self.k); LO = np.tile(lon, self.k)
        h = self.base.hs(LA, LO, T).reshape(self.k, n)
        d = self.base.direction(LA, LO, T).reshape(self.k, n)
        s = self.members[0].sigma0 + self.members[0].sigma_jour * np.maximum(t, 0.0) / 24.0
        xi = np.stack([m._xi(lat, lon) for m in self.members])
        return h * np.exp(s * xi - s ** 2 / 2), d
