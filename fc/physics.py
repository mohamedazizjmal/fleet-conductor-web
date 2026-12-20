"""Modèle physique de la section 2 : puissance, carburant, CO2, ETS, FuelEU, inconfort."""
import numpy as np


class ShipModel:
    def __init__(self, row, fuels, cfg):
        self.id = row["ship_id"]
        self.name = row["name"]
        self.cfg = cfg
        self.k = float(row["k_prop"])
        self.L = float(row["loa_m"])
        self.gt = float(row["gt"])
        self.pax = int(row["pax_max"])
        self.vmin = float(row["speed_min_kn"])
        self.vmax = float(row["speed_max_kn"])
        self.v_service = float(row["speed_service_kn"])
        self.hotel_sea = float(row["hotel_load_sea_mw"])
        self.hotel_port = float(row["hotel_load_port_mw"])
        self.sfoc = float(row["sfoc_g_kwh"])
        self.hs_safety = float(row["hs_safety_max_m"])
        self.hs_comfort = float(row["hs_comfort_max_m"])
        self.shore_power = bool(row["shore_power"])
        self.mega = self.pax > cfg.mega_pax
        self.home = cfg.start_port_override.get(self.id, row["homeport_id"])
        self.end = cfg.end_port_override.get(self.id, self.home)
        # carburant : SECA partout -> HFO seulement avec épurateur (section 2.3)
        fuel = row["main_fuel"]
        if fuel == "HFO" and not bool(row["scrubber"]):
            fuel = "MGO"
        self.fuel = fuel
        f = fuels.loc[fuel]
        self.price = float(f["price_usd_per_t"]) * cfg.eur_per_usd      # € / t
        self.cf = float(f["cf_co2_t_per_t"])                              # t CO2 / t
        self.lcv = float(f["lcv_mj_per_kg"])                              # MJ / kg
        self.wtw = float(f["wtw_ghg_gco2e_per_mj"])                       # g CO2e / MJ
        self.beta = cfg.beta_ref * cfg.L_ref / self.L
        self.gamma = cfg.gamma_ref * np.sqrt(cfg.L_ref / self.L)
        self.h0 = cfg.h0_ref * np.sqrt(self.L / cfg.L_ref)

    # -- vitesse économique (section 2.1) --
    def v_eco(self):
        return (self.hotel_sea / (2 * self.k)) ** (1 / 3)

    def _money(self, fuel_t, phi):
        co2 = fuel_t * self.cf
        mj = fuel_t * 1000.0 * self.lcv
        return dict(fuel_t=fuel_t, co2=co2,
                    cost=fuel_t * self.price + self.cfg.ets_price * phi * co2,
                    ets=self.cfg.ets_price * phi * co2,
                    cb=(self.cfg.fueleu_target - self.wtw) * mj * phi)

    def leg(self, dist, heading, hs, wdir, v, idle_h, phi):
        """Un trajet : segments (dist nm, cap), vagues sur chaque segment, vitesse v, attente idle_h."""
        tau = dist / v
        cos = np.cos(np.radians(wdir - heading))      # 1 = mer de face
        p = self.k * v ** 3 * (1 + self.beta * hs ** 2 * (1 + cos) / 2)
        fuel = (((p + self.hotel_sea) * tau).sum() + self.hotel_sea * idle_h) * self.sfoc / 1000.0
        # une petite mer ne fait presque pas bouger un grand navire : seuil h0 croissant avec la longueur
        a = self.gamma * np.maximum(hs - self.h0, 0.0) * (0.6 + 0.4 * cos)
        msdv = float(np.sqrt((a ** 2 * tau * 3600.0).sum()))
        pct = min(self.cfg.K_m * msdv, 60.0)
        out = self._money(float(fuel), phi)
        out.update(sick=self.pax * pct / 100.0, msdv=msdv, max_hs=float(hs.max()),
                   hours_over_comfort=float(tau[hs > self.hs_comfort].sum()))
        return out

    def leg_batch(self, dist, heading, hs, wdir, v, idle_h, phi):
        """Même calcul que leg(), pour K réalisations de la météo à la fois : hs, wdir de forme (K, n).
        Retourne des tableaux de longueur K."""
        tau = dist / v
        cos = np.cos(np.radians(wdir - heading))
        p = self.k * v ** 3 * (1 + self.beta * hs ** 2 * (1 + cos) / 2)
        fuel = (((p + self.hotel_sea) * tau).sum(axis=1) + self.hotel_sea * idle_h) * self.sfoc / 1000.0
        a = self.gamma * np.maximum(hs - self.h0, 0.0) * (0.6 + 0.4 * cos)
        msdv = np.sqrt((a ** 2 * tau * 3600.0).sum(axis=1))
        pct = np.minimum(self.cfg.K_m * msdv, 60.0)
        out = self._money(fuel, phi)
        out.update(sick=self.pax * pct / 100.0, max_hs=hs.max(axis=1))
        return out

    def call(self, hours, eu, ops):
        """Une escale : charge hôtelière au fioul, ou électricité si branché (ops)."""
        if ops:
            out = self._money(0.0, eu)
            out["cost"] += self.hotel_port * hours * self.cfg.elec_price
            out["elec_mwh"] = self.hotel_port * hours
            return out
        out = self._money(self.hotel_port * hours * self.sfoc / 1000.0, eu)
        out["elec_mwh"] = 0.0
        return out
