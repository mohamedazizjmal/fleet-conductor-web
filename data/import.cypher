// =====================================================================
// Fleet Conductor - Import du graphe de connaissances (Neo4j 5.x)
// Copier les CSV dans le dossier import/ de Neo4j, puis exécuter ce script.
// =====================================================================

// ---------- 1. Contraintes d'unicité ----------
CREATE CONSTRAINT company_id IF NOT EXISTS FOR (c:Company) REQUIRE c.company_id IS UNIQUE;
CREATE CONSTRAINT ship_id IF NOT EXISTS FOR (s:Ship) REQUIRE s.ship_id IS UNIQUE;
CREATE CONSTRAINT port_id IF NOT EXISTS FOR (p:Port) REQUIRE p.port_id IS UNIQUE;
CREATE CONSTRAINT basin_name IF NOT EXISTS FOR (b:Basin) REQUIRE b.name IS UNIQUE;
CREATE CONSTRAINT fuel_id IF NOT EXISTS FOR (f:Fuel) REQUIRE f.fuel_id IS UNIQUE;
CREATE CONSTRAINT wzone_id IF NOT EXISTS FOR (w:WeatherZone) REQUIRE w.zone_id IS UNIQUE;
CREATE CONSTRAINT rzone_id IF NOT EXISTS FOR (r:RegulatoryZone) REQUIRE r.zone_id IS UNIQUE;
CREATE CONSTRAINT reg_id IF NOT EXISTS FOR (r:Regulation) REQUIRE r.reg_id IS UNIQUE;

// ---------- 2. Compagnies ----------
LOAD CSV WITH HEADERS FROM 'file:///companies.csv' AS row
MERGE (c:Company {company_id: row.company_id})
SET c.name = row.name, c.group = row.group, c.country = row.country;

// ---------- 3. Carburants ----------
LOAD CSV WITH HEADERS FROM 'file:///fuels.csv' AS row
MERGE (f:Fuel {fuel_id: row.fuel_id})
SET f.name = row.name,
    f.sulfur_pct = toFloat(row.sulfur_pct),
    f.cf_co2 = toFloat(row.cf_co2_t_per_t),
    f.lcv_mj_kg = toFloat(row.lcv_mj_per_kg),
    f.wtw_gco2e_mj = toFloat(row.wtw_ghg_gco2e_per_mj),
    f.price_usd_t = toFloat(row.price_usd_per_t);

// ---------- 4. Ports + bassins ----------
LOAD CSV WITH HEADERS FROM 'file:///ports.csv' AS row
MERGE (p:Port {port_id: row.port_id})
SET p.name = row.name, p.city = row.city, p.country = row.country_iso,
    p.eu_member = toBoolean(row.eu_member),
    p.location = point({latitude: toFloat(row.lat), longitude: toFloat(row.lon)}),
    p.lat = toFloat(row.lat), p.lon = toFloat(row.lon),
    p.cruise_berths = toInteger(row.cruise_berths),
    p.max_loa_m = toFloat(row.max_loa_m),
    p.max_draft_m = toFloat(row.max_draft_m),
    p.max_gt = toInteger(row.max_gt),
    p.tender_only = toBoolean(row.tender_only),
    p.tender_capacity_pax_h = toInteger(row.tender_capacity_pax_h),
    p.shore_power_connectors = toInteger(row.shore_power_connectors),
    p.lng_bunkering = toBoolean(row.lng_bunkering),
    p.max_ships_per_day = toInteger(row.max_ships_per_day),
    p.max_megaships_per_day = toInteger(row.max_megaships_per_day),
    p.max_pax_per_day = toInteger(row.max_pax_per_day),
    p.max_pax_per_ship = toInteger(row.max_pax_per_ship),
    p.is_homeport = toBoolean(row.is_homeport),
    p.attractiveness = toInteger(row.attractiveness),
    p.min_stay_h = toFloat(row.min_stay_h),
    p.port_fee_eur_per_gt = toFloat(row.port_fee_eur_per_gt),
    p.phase_trafic = toInteger(row.phase_trafic),
    p.jeu = coalesce(row.jeu, 'base'),
    p.passagers_croisiere_an = toInteger(row.passagers_croisiere_an),
    p.passagers_annee = toInteger(row.passagers_annee),
    p.data_quality = row.data_quality
MERGE (b:Basin {name: row.basin})
MERGE (p)-[:IN_BASIN]->(b);

// ---------- 5. Navires ----------
LOAD CSV WITH HEADERS FROM 'file:///ships.csv' AS row
MERGE (s:Ship {ship_id: row.ship_id})
SET s.name = row.name, s.ship_class = row.ship_class,
    s.build_year = toInteger(row.build_year), s.gt = toInteger(row.gt),
    s.loa_m = toFloat(row.loa_m), s.beam_m = toFloat(row.beam_m), s.draft_m = toFloat(row.draft_m),
    s.pax_max = toInteger(row.pax_max), s.crew = toInteger(row.crew),
    s.speed_min_kn = toFloat(row.speed_min_kn), s.speed_service_kn = toFloat(row.speed_service_kn),
    s.speed_max_kn = toFloat(row.speed_max_kn),
    s.imo = row.imo,
    s.installed_power_mw = toFloat(row.installed_power_mw),
    s.prop_motor_power_mw = toFloat(row.prop_motor_power_mw),
    s.hotel_load_sea_mw = toFloat(row.hotel_load_sea_mw),
    s.hotel_load_port_mw = toFloat(row.hotel_load_port_mw),
    s.sfoc_g_kwh = toFloat(row.sfoc_g_kwh),
    s.scrubber = toBoolean(row.scrubber), s.shore_power = toBoolean(row.shore_power),
    s.hs_comfort_max_m = toFloat(row.hs_comfort_max_m), s.hs_safety_max_m = toFloat(row.hs_safety_max_m),
    s.cii_rating_ref = row.cii_rating_ref,
    // coefficient k de la loi cubique : P_prop = k * v^3  (MW / kn^3)
    // calé sur la puissance des moteurs de propulsion à la vitesse maximale
    s.k_prop = toFloat(row.prop_motor_power_mw) / (toFloat(row.speed_max_kn)^3),
    s.quality_dims = row.quality_dims, s.quality_power = row.quality_power,
    s.quality_hotel_sfoc = row.quality_hotel_sfoc
WITH s, row
MATCH (c:Company {company_id: row.company_id})
MERGE (c)-[:OPERATES]->(s)
WITH s, row
MATCH (h:Port {port_id: row.homeport_id})
MERGE (s)-[:HOMEPORT]->(h)
WITH s, row
MERGE (b:Basin {name: row.basin})
MERGE (s)-[:DEPLOYED_IN]->(b)
WITH s, row
UNWIND split(row.fuels_allowed, '|') AS fid
MATCH (f:Fuel {fuel_id: fid})
MERGE (s)-[r:CAN_BURN]->(f)
SET r.main = (fid = row.main_fuel);

// ---------- 6. Zones météo ----------
LOAD CSV WITH HEADERS FROM 'file:///weather_zones.csv' AS row
MERGE (w:WeatherZone {zone_id: row.zone_id})
SET w.name = row.name, w.dominant_wind = row.dominant_wind, w.season = row.season,
    w.lat_min = toFloat(row.lat_min), w.lat_max = toFloat(row.lat_max),
    w.lon_min = toFloat(row.lon_min), w.lon_max = toFloat(row.lon_max),
    w.hs_extreme_m = toFloat(row.hs_extreme_m), w.risk_level = row.risk_level;

// ---------- 7. Zones réglementaires ----------
LOAD CSV WITH HEADERS FROM 'file:///regulatory_zones.csv' AS row
MERGE (r:RegulatoryZone {zone_id: row.zone_id})
SET r.name = row.name, r.zone_type = row.zone_type,
    r.lat_min = toFloat(row.lat_min), r.lat_max = toFloat(row.lat_max),
    r.lon_min = toFloat(row.lon_min), r.lon_max = toFloat(row.lon_max),
    r.center = CASE WHEN row.center_lat IS NULL THEN null
               ELSE point({latitude: toFloat(row.center_lat), longitude: toFloat(row.center_lon)}) END,
    r.radius_nm = toFloat(row.radius_nm);

// ---------- 8. Réglementations ----------
LOAD CSV WITH HEADERS FROM 'file:///regulations.csv' AS row
MERGE (g:Regulation {reg_id: row.reg_id})
SET g.name = row.name, g.authority = row.authority, g.category = row.category,
    g.parameter = row.parameter, g.value = row.value, g.unit = row.unit,
    g.in_force_since = row.in_force_since, g.notes = row.notes;

// Liens Regulation -> cibles (une passe par type de cible)
LOAD CSV WITH HEADERS FROM 'file:///regulation_targets.csv' AS row
WITH row WHERE row.target_label = 'RegulatoryZone'
MATCH (g:Regulation {reg_id: row.reg_id}), (z:RegulatoryZone {zone_id: row.target_id})
MERGE (z)-[:SUBJECT_TO]->(g);

LOAD CSV WITH HEADERS FROM 'file:///regulation_targets.csv' AS row
WITH row WHERE row.target_label = 'Port'
MATCH (g:Regulation {reg_id: row.reg_id}), (p:Port {port_id: row.target_id})
MERGE (p)-[:SUBJECT_TO]->(g);

LOAD CSV WITH HEADERS FROM 'file:///regulation_targets.csv' AS row
WITH row WHERE row.target_label = 'PortGroup'
MATCH (g:Regulation {reg_id: row.reg_id}), (p:Port)
WHERE p.eu_member = (row.target_id = 'EU_PORTS')
MERGE (p)-[:SUBJECT_TO]->(g);

LOAD CSV WITH HEADERS FROM 'file:///regulation_targets.csv' AS row
WITH row WHERE row.target_label = 'ShipGroup'
MATCH (g:Regulation {reg_id: row.reg_id}), (s:Ship)
MERGE (g)-[:APPLIES_TO]->(s);

// ---------- 9. Relations dérivées ----------
// 9a. Port situé dans une zone météo (rectangle)
MATCH (p:Port), (w:WeatherZone)
WHERE p.lat >= w.lat_min AND p.lat <= w.lat_max AND p.lon >= w.lon_min AND p.lon <= w.lon_max
MERGE (p)-[:IN_WEATHER_ZONE]->(w);

// 9b. Port situé dans une zone réglementaire rectangulaire
MATCH (p:Port), (r:RegulatoryZone)
WHERE r.lat_min IS NOT NULL
  AND p.lat >= r.lat_min AND p.lat <= r.lat_max AND p.lon >= r.lon_min AND p.lon <= r.lon_max
MERGE (p)-[:IN_REG_ZONE]->(r);

// 9c. Compatibilité navire-port
//     max_draft_m = tirant d'eau maximal admis pour un navire (pas de marge supplémentaire)
//     max_gt / max_pax_per_ship = interdictions réglementaires (Venise, Villefranche)
MATCH (s:Ship), (p:Port)
WITH s, p,
     ((p.max_gt IS NULL OR s.gt <= p.max_gt)
      AND (p.max_pax_per_ship IS NULL OR s.pax_max <= p.max_pax_per_ship)) AS allowed,
     (p.tender_only = true) AS by_tender,
     (p.max_draft_m IS NOT NULL AND s.draft_m <= p.max_draft_m
      AND p.max_loa_m IS NOT NULL AND s.loa_m <= p.max_loa_m) AS fits_berth,
     (p.tender_capacity_pax_h > 0) AS tender_available
WITH s, p, by_tender, tender_available, (allowed AND fits_berth) AS by_berth, allowed
WHERE allowed AND (by_tender OR by_berth OR tender_available)
MERGE (s)-[c:COMPATIBLE_WITH]->(p)
SET c.mode = CASE WHEN by_berth THEN 'quai' ELSE 'mouillage' END,
    c.shore_power_possible = (by_berth AND s.shore_power AND p.shore_power_connectors > 0);

// 9d. Contraintes de capacité des ports, explicites (une ressource partagée du problème maître par nœud)
MATCH (p:Port)
UNWIND [['berth', p.cruise_berths, 'postes à quai pour paquebots', 'postes'],
        ['ships_per_day', p.max_ships_per_day, 'navires de croisière par jour', 'navires/jour'],
        ['pax_per_day', p.max_pax_per_day, 'passagers débarqués par jour', 'passagers/jour'],
        ['megaships_per_day', p.max_megaships_per_day, 'mégapaquebots par jour', 'navires/jour'],
        ['shore_power', p.shore_power_connectors, 'prises électriques à quai', 'prises'],
        ['tender_pax_h', p.tender_capacity_pax_h, 'débit des chaloupes', 'passagers/heure']] AS c
WITH p, c WHERE c[1] IS NOT NULL AND c[1] > 0
MERGE (k:Capacity {id: p.port_id + '_' + c[0]})
SET k.kind = c[0], k.limit = c[1], k.label = c[2], k.unit = c[3], k.port_id = p.port_id
MERGE (p)-[:HAS_CAPACITY]->(k);

// =====================================================================
// Requêtes d'exemple
// =====================================================================

// Q1. Ports accessibles au quai pour MSC World Europa
// MATCH (s:Ship {ship_id:'S1'})-[c:COMPATIBLE_WITH {mode:'quai'}]->(p:Port) RETURN p.name, p.basin ORDER BY p.name;

// Q2. Ports où les grands navires sont exclus ou doivent mouiller
// MATCH (s:Ship) WHERE s.gt > 100000
// MATCH (p:Port) WHERE NOT (s)-[:COMPATIBLE_WITH {mode:'quai'}]->(p)
// RETURN s.name, collect(p.name) AS ports_exclus_ou_mouillage;

// Q3. Réglementations applicables à une escale donnée
// MATCH (p:Port {port_id:'TUN'})-[:SUBJECT_TO|IN_REG_ZONE*1..2]->(x) RETURN p.name, labels(x), x.name;

// Q4. Taux EU ETS pour un trajet Marseille -> La Goulette
// MATCH (a:Port {port_id:'MRS'}), (b:Port {port_id:'TUN'})
// RETURN CASE WHEN a.eu_member AND b.eu_member THEN 1.0
//             WHEN a.eu_member OR b.eu_member THEN 0.5 ELSE 0.0 END AS ets_coverage;

// Q5. Ressources partagées rares (contraintes couplantes du problème maître)
// MATCH (p:Port) WHERE p.max_ships_per_day IS NOT NULL OR p.max_pax_per_day IS NOT NULL OR p.tender_only
// RETURN p.name, p.cruise_berths, p.max_ships_per_day, p.max_pax_per_day, p.tender_capacity_pax_h;

// Q6. Mise en commun FuelEU possible : navires du même groupe
// MATCH (c1:Company)-[:OPERATES]->(s1:Ship), (c2:Company)-[:OPERATES]->(s2:Ship)
// WHERE c1.group = c2.group AND s1.ship_id < s2.ship_id RETURN c1.group, s1.name, s2.name;
