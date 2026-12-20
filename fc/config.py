"""Paramètres globaux du prototype Fleet Conductor.

Tous les prix sont des paramètres de scénario (pas des données) : on les change ici.
"""
from dataclasses import dataclass, field


@dataclass
class Config:
    data_dir: str = "data"

    # --- Grille de mer -------------------------------------------------------
    grid_res: float = 0.1            # degrés
    lat_min: float = 30.0
    lat_max: float = 46.0
    lon_min: float = -6.0
    lon_max: float = 36.5
    n_routes: int = 3                # routes candidates statiques par couple de ports

    # --- Navigation optimisée (v2) -------------------------------------------
    routage_dynamique: bool = True   # + une route météo recalculée pour chaque heure de départ
    v_routage_kn: float = 17.0       # vitesse de référence pour estimer l'heure de passage dans chaque case
    vitesse_variable: bool = True    # profil de vitesse optimisé tronçon par tronçon (horaire imposé)
    incertitude: bool = False        # coût espéré sur un ensemble de prévisions + contrainte de sécurité probabiliste
    n_membres: int = 8               # membres de l'ensemble de prévision (optimisation)
    alpha_securite: float = 0.10     # probabilité maximale de dépasser le seuil de sécurité Hs d'un navire
    sigma0: float = 0.08             # erreur relative sur Hs à l'échéance 0
    sigma_jour: float = 0.04         # + erreur relative par jour d'échéance (≈ 35 % à J+7)
    decalage_h_jour: float = 2.0     # erreur de calendrier des tempêtes (h) par jour d'échéance

    # --- Calendrier d'une croisière ------------------------------------------
    horizon_days: int = 7            # départ jour 0 au soir, retour jour 7 au matin
    dep_hours: tuple = (17, 19)      # heures de départ possibles d'une escale
    arr_hours: tuple = (7, 9)        # heures d'arrivée possibles
    max_nights_per_leg: int = 2      # 2 = un jour de mer possible entre deux escales
    min_calls: int = 4
    max_calls: int = 6

    # --- Prix (paramètres de scénario) ---------------------------------------
    eur_per_usd: float = 0.92
    ets_price: float = 70.0          # € / t CO2 (EU ETS)
    elec_price: float = 150.0        # € / MWh (électricité à quai)
    fueleu_target: float = 89.34     # g CO2e / MJ (2025-2029)
    # pénalité FuelEU ~2400 € par t VLSFO-équivalent manquante, ramenée à € par g CO2e
    fueleu_penalty_eur_per_g: float = 2400.0 / (91.0 * 41000.0)

    # --- Poids de l'objectif agrégé (section 6 du doc) -----------------------
    w_sat: float = 3.0               # € par point de satisfaction (attractivité x passager)
    w_sick: float = 200.0            # € par passager malade attendu
    tender_sat_factor: float = 0.9   # une escale au mouillage satisfait un peu moins

    # --- Modèle physique simplifié (section 2) -------------------------------
    beta_ref: float = 0.03           # résistance ajoutée : beta_n = beta_ref * L_ref / L_n
    gamma_ref: float = 0.05          # a_rms = gamma_n * Hs * h(theta), gamma_n = gamma_ref * sqrt(L_ref / L_n)
    h0_ref: float = 1.5              # houle sans effet sur le confort : h0_n = h0_ref * sqrt(L_n / L_ref)
    L_ref: float = 300.0
    K_m: float = 1.0 / 3.0           # ISO 2631-1, % malades = K_m * MSDV
    mega_pax: int = 5000             # seuil "mégapaquebot" (règle de Palma)

    # --- Génération de colonnes ----------------------------------------------
    big_m: float = 1e8               # coût des écarts de capacité (doit dominer tout gain d'une escale)
    max_cg_iter: int = 200
    cols_per_ship: int = 5           # colonnes ajoutées par navire et par itération
    rc_tol: float = 1e-3
    gap_tol: float = 1e-5

    ship_ids: list = field(default_factory=lambda: ["S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8"])
    # fin de croisière : port d'attache, sauf repositionnement
    end_port_override: dict = field(default_factory=lambda: {"S8": "BCN"})
    start_port_override: dict = field(default_factory=dict)
    ports_etendus: bool = False          # inclure les 6 ports ajoutés (jeu "etendu" de ports.csv)
    attractivite: str = "experte"        # "experte" (notes 1-10) ou "calibree" (fréquentation réelle)

    def tag_navigation(self):
        """Suffixe de cache : les options de navigation changent les trajets."""
        if not (self.routage_dynamique or self.vitesse_variable or self.incertitude):
            return "_v1"
        t = "_v2"
        if not self.routage_dynamique:
            t += "_nodyn"
        if not self.vitesse_variable:
            t += "_vconst"
        if self.incertitude:
            t += f"_sto{self.n_membres}"
            if (self.sigma0, self.sigma_jour, self.decalage_h_jour, self.alpha_securite) != (0.08, 0.04, 2.0, 0.10):
                t += f"_s{self.sigma0:g}-{self.sigma_jour:g}-{self.decalage_h_jour:g}-a{self.alpha_securite:g}"
        return t
