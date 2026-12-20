"""Grille de mer de la Méditerranée et routes candidates entre ports (section 3.1).

- masque terre/mer : global-land-mask (données embarquées, pas de réseau) ;
- détroits étroits forcés en mer (Messine, Bonifacio, Dardanelles) ;
- on garde la composante connexe de la Méditerranée (pas le golfe de Gascogne) ;
- graphe à 8 voisins pondéré par la distance en milles nautiques ;
- 3 routes candidates par couple : la plus courte, une variante, une route "météo".
"""
import numpy as np
from scipy import ndimage
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import dijkstra
from global_land_mask import globe

R_NM = 3440.065  # rayon terrestre en milles nautiques

# Détroits à ouvrir de force (polylignes lat, lon) : trop étroits pour une grille à 0,1°
FORCED_STRAITS = {
    "Messine": [(38.30, 15.64), (38.20, 15.63), (38.05, 15.57)],
    "Bonifacio": [(41.40, 9.05), (41.33, 9.20), (41.30, 9.40)],
    "Dardanelles": [(39.98, 26.10), (40.10, 26.28), (40.22, 26.42), (40.40, 26.66), (40.48, 26.85), (40.55, 27.05)],
}


def haversine_nm(lat1, lon1, lat2, lon2):
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dl = np.radians(lon2 - lon1)
    a = np.sin((p2 - p1) / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return 2 * R_NM * np.arcsin(np.sqrt(a))


def bearing_deg(lat1, lon1, lat2, lon2):
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dl = np.radians(lon2 - lon1)
    x = np.sin(dl) * np.cos(p2)
    y = np.cos(p1) * np.sin(p2) - np.sin(p1) * np.cos(p2) * np.cos(dl)
    return (np.degrees(np.arctan2(x, y)) + 360) % 360


class SeaGrid:
    def __init__(self, cfg):
        self.cfg = cfg
        r = cfg.grid_res
        self.lats = np.arange(cfg.lat_min + r / 2, cfg.lat_max, r)
        self.lons = np.arange(cfg.lon_min + r / 2, cfg.lon_max, r)
        LON, LAT = np.meshgrid(self.lons, self.lats)
        sea = ~globe.is_land(LAT, LON)
        for pts in FORCED_STRAITS.values():
            for (a, b), (c, d) in zip(pts[:-1], pts[1:]):
                for t in np.linspace(0, 1, 60):
                    i = int((a + t * (c - a) - cfg.lat_min) / r)
                    j = int((b + t * (d - b) - cfg.lon_min) / r)
                    sea[i, j] = True
        # composante connexe contenant le centre de la Méditerranée occidentale
        lab, _ = ndimage.label(sea, structure=np.ones((3, 3)))
        seed = lab[int((38.0 - cfg.lat_min) / r), int((5.0 - cfg.lon_min) / r)]
        sea = lab == seed
        self.sea = sea
        self.idx = -np.ones(sea.shape, dtype=np.int64)
        ii, jj = np.nonzero(sea)
        self.idx[ii, jj] = np.arange(len(ii))
        self.cell_lat = self.lats[ii]
        self.cell_lon = self.lons[jj]
        self.n = len(ii)
        self._build_graph(ii, jj)

    def _build_graph(self, ii, jj):
        rows, cols, w = [], [], []
        H, W = self.sea.shape
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                if di == 0 and dj == 0:
                    continue
                ni, nj = ii + di, jj + dj
                ok = (ni >= 0) & (ni < H) & (nj >= 0) & (nj < W)
                ok[ok] &= self.sea[ni[ok], nj[ok]]
                a = self.idx[ii[ok], jj[ok]]
                b = self.idx[ni[ok], nj[ok]]
                rows.append(a); cols.append(b)
                w.append(haversine_nm(self.cell_lat[a], self.cell_lon[a], self.cell_lat[b], self.cell_lon[b]))
        self.e_from = np.concatenate(rows)
        self.e_to = np.concatenate(cols)
        self.e_dist = np.concatenate(w)
        self.G = csr_matrix((self.e_dist, (self.e_from, self.e_to)), shape=(self.n, self.n))

    def snap(self, lat, lon):
        """Cellule de mer la plus proche d'un port."""
        d = haversine_nm(lat, lon, self.cell_lat, self.cell_lon)
        return int(np.argmin(d))

    @staticmethod
    def _path(pred, src, dst):
        path, k = [], dst
        while k != src:
            if k < 0:
                return None
            path.append(k)
            k = pred[k]
        path.append(src)
        return path[::-1]

    def routes(self, port_cells: dict, hs_mean=None):
        """Routes candidates pour tous les couples ordonnés de ports.

        port_cells : {port_id: cell}. hs_mean : Hs moyen par cellule sur l'horizon
        (pour la route "météo"). Retourne {(i, j): [route, ...]} ; une route est un
        dict avec les cellules, les distances et les caps des segments.
        """
        ids = list(port_cells)
        cells = [port_cells[p] for p in ids]
        out = {}
        D1, P1 = dijkstra(self.G, indices=cells, return_predecessors=True)
        Gw = None
        if hs_mean is not None:
            f = 1.0 + 0.15 * np.maximum(hs_mean[self.e_from], hs_mean[self.e_to]) ** 2
            Gw = csr_matrix((self.e_dist * f, (self.e_from, self.e_to)), shape=(self.n, self.n))
            _, Pw = dijkstra(Gw, indices=cells, return_predecessors=True)
        for a, pi in enumerate(ids):
            for b, pj in enumerate(ids):
                if a == b or not np.isfinite(D1[a, cells[b]]):
                    continue
                cand = [self._path(P1[a], cells[a], cells[b])]
                if Gw is not None:
                    cand.append(self._path(Pw[a], cells[a], cells[b]))
                out[(pi, pj)] = cand
        # variante : on pénalise le voisinage de la route la plus courte (fait à la demande)
        self._ids, self._cells = ids, cells
        return out

    def _tree_length(self, pred):
        """Distance (nm) de chaque case à la racine le long de l'arbre des plus courts chemins
        (saut de pointeurs vectorisé : log2(n) passes au lieu d'une boucle sur les cases)."""
        n = self.n
        ok = pred >= 0
        L = np.zeros(n)
        L[ok] = haversine_nm(self.cell_lat[pred[ok]], self.cell_lon[pred[ok]], self.cell_lat[ok], self.cell_lon[ok])
        A = np.where(ok, pred, -1)
        for _ in range(40):
            m = A >= 0
            if not m.any():
                break
            L2 = L.copy()
            L2[m] += L[A[m]]
            A2 = A.copy()
            A2[m] = A[A[m]]
            L, A = L2, A2
        return L

    def dynamic_routes(self, port_cells, pairs, waves, dep_times, v_ref, hs_block=5.0,
                       a=0.03, b=0.30, passes=2):
        """Routage météo dépendant du temps (« route libre »).

        Pour chaque port de départ i et chaque heure de départ t0 :
          1. heure de passage estimée dans chaque case : t0 + distance depuis i / v_ref ;
          2. Dijkstra avec un coût d'arête = distance x (1 + a Hs² + b max(Hs - 2, 0)²),
             Hs étant lu À L'HEURE DE PASSAGE (les cases au-delà de hs_block sont presque interdites) ;
          3. on relit l'heure de passage le long de l'arbre trouvé et on recommence (point fixe).
        La route n'est donc plus choisie dans une liste figée : elle est calculée case par case
        sur toute la grille, pour chaque départ. Retourne {(i, j, t0): chemin}.
        """
        dests = {}
        for (i, j) in pairs:
            dests.setdefault(i, []).append(j)
        out = {}
        for i, js in dests.items():
            ci = port_cells[i]
            d0, P0 = dijkstra(self.G, indices=ci, return_predecessors=True)
            base_len = np.where(np.isfinite(d0), d0, 3000.0)
            for t0 in dep_times:
                L = base_len
                for _ in range(passes):
                    t_est = t0 + np.minimum(L, 3000.0) / v_ref
                    hs = waves.hs(self.cell_lat, self.cell_lon, t_est)
                    he = np.maximum(hs[self.e_from], hs[self.e_to])
                    f = 1.0 + a * he ** 2 + b * np.maximum(he - 2.0, 0.0) ** 2
                    f = np.where(he > hs_block, f * 50.0, f)
                    Gw = csr_matrix((self.e_dist * f, (self.e_from, self.e_to)), shape=(self.n, self.n))
                    _, P = dijkstra(Gw, indices=ci, return_predecessors=True)
                    L = self._tree_length(P)
                for j in js:
                    p = self._path(P, ci, port_cells[j])
                    if p is not None:
                        out[(i, j, t0)] = p
        return out

    def variant(self, path, src, dst):
        """Route alternative : coûts x1,3 autour de la route la plus courte."""
        near = np.zeros(self.n, bool)
        near[path] = True
        # dilatation d'une cellule
        nb = self.e_to[near[self.e_from]]
        near[nb] = True
        f = np.where(near[self.e_from] | near[self.e_to], 1.3, 1.0)
        Gv = csr_matrix((self.e_dist * f, (self.e_from, self.e_to)), shape=(self.n, self.n))
        _, P = dijkstra(Gv, indices=src, return_predecessors=True)
        return self._path(P, src, dst)

    def describe(self, path):
        """Segments d'une route : milieu, distance (nm), cap (deg)."""
        la, lo = self.cell_lat[path], self.cell_lon[path]
        dist = haversine_nm(la[:-1], lo[:-1], la[1:], lo[1:])
        head = bearing_deg(la[:-1], lo[:-1], la[1:], lo[1:])
        return {"cells": np.asarray(path), "lat": (la[:-1] + la[1:]) / 2, "lon": (lo[:-1] + lo[1:]) / 2,
                "dist": dist, "heading": head, "length_nm": float(dist.sum())}
