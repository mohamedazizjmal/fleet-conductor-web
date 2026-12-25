# Fleet Conductor — planification optimale d'une flotte de paquebots en Méditerranée

**Tableau de bord en ligne : https://fleet-conductor.vercel.app**

Projet de recherche opérationnelle — ESSAI (École Supérieure de la Statistique et de l'Analyse de l'Information),
2ᵉ année du cycle ingénieur. Auteur : **Mohamed Aziz Jmal**.

Ce dépôt contient la **version en ligne** du projet : le tableau de bord, le moteur d'optimisation nécessaire au
simulateur, et les résultats calculés. Il est déployé automatiquement sur Vercel à chaque modification.

---

## Le problème

Huit paquebots de croisière doivent chacun faire une boucle d'une semaine en Méditerranée, avec des escales dans
34 ports. Les plans des navires ne sont pas indépendants : ils se disputent les mêmes quais, les mêmes quotas de
passagers et les mêmes créneaux. La météo (houle) change la consommation, la sécurité et le confort des
passagers. Il faut choisir, pour toute la flotte à la fois, les escales, les horaires, les routes et les vitesses
qui minimisent le coût total (carburant, quotas carbone ETS, FuelEU Maritime, mal de mer), en respectant toutes
les contraintes.

Le nombre de plans possibles dépasse 10⁹ : on ne peut pas les énumérer.

## La méthode (recherche opérationnelle)

| Étape | Méthode |
| --- | --- |
| Modèle | programme linéaire en nombres entiers : un itinéraire par navire, contraintes de capacité des ports |
| Résolution | **génération de colonnes** (décomposition de Dantzig-Wolfe) |
| Problème maître | simplexe (GLOP, OR-Tools) ; ses **variables duales** sont les **prix de congestion** des quais et quotas |
| Sous-problème | **programmation dynamique** par navire : meilleur itinéraire au vu des prix de congestion |
| Preuve d'optimalité | **borne de Lagrange** : écart de 0 % entre la borne et la solution trouvée |
| Solution entière | price-and-branch avec le solveur **SCIP** |
| Multi-objectif | front de Pareto coût / CO₂ / confort par la méthode **AUGMECON** (ε-contrainte) |
| Routage météo | **Dijkstra dépendant du temps** sur 25 583 cases de mer |
| Vitesse | profil optimal par **multiplicateurs de Lagrange** (v ∝ a^(-1/3)), bornes par *water-filling* |
| Incertitude | ensemble de prévisions perturbées et **contrainte en probabilité** P(houle > seuil) ≤ 10 % |

Les données (navires, ports, carburants, zones météo et réglementaires, réglementations) sont stockées dans un
**graphe de connaissances Neo4j**, et le plan optimal y est réécrit.

## Le tableau de bord

| Onglet | Ce qu'on y voit |
| --- | --- |
| Vue d'ensemble | coût, CO₂, quotas ETS, passagers malades, escales ; comparaison avec un plan naïf |
| Carte | routes de la flotte, navires heure par heure (lecture animée), houle en fond, comparaison de deux scénarios |
| Fiche navire | caractéristiques, vitesses et carburant par trajet, prix de la coordination |
| Quais | occupation des quais de chaque port (diagramme de Gantt, carte de chaleur) |
| Prix de congestion | variables duales du problème maître : ce que vaut une heure de quai ou un quota |
| Alertes | trajets au-delà des seuils de houle, points réglementaires |
| Scénarios | calme, mistral, haute saison, fermeture d'un port, semaine réelle, **plan du jour** |
| Front de Pareto | compromis coût / CO₂ / confort |
| Sensibilité | effet du prix du carbone et des paramètres |
| Simulateur | recalcule le plan optimal après un imprévu (port fermé, tempête…) |
| Comparateur de trajet | toutes les variantes d'un trajet : consommation, durée, sécurité, confort |
| Graphe Neo4j | le graphe de connaissances, interactif, avec la requête Cypher de chaque vue |
| Assistant IA | questions en français, traduites en Cypher et exécutées sur la base Neo4j |

## Le plan du jour, mis à jour chaque nuit

Chaque nuit, une tâche GitHub Actions (`.github/workflows/plan-du-jour.yml`) :

1. télécharge la prévision de vagues réelle des 8 prochains jours (Open-Meteo Marine) ;
2. calcule le plan optimal de la semaine qui commence le jour même ;
3. l'ajoute au dépôt (`results/reel_prevision_<date>/`), ce qui redéploie le site ;
4. réécrit les plans dans la base Neo4j en ligne (Neo4j Aura) utilisée par l'assistant.

Elle peut aussi être lancée à la main : onglet **Actions → Plan du jour → Run workflow**.

## Architecture

```
GitHub Actions (chaque nuit) ──► results/ ──► Vercel (tableau de bord Dash, Python)
          │                                         │
          └──────────────► Neo4j Aura ◄─────────────┘  (assistant IA ; Groq pour le langage naturel)
```

| Dossier / fichier | Rôle |
| --- | --- |
| `app.py` | point d'entrée Vercel |
| `dashboard/` | tableau de bord Dash (onglets, styles) |
| `fc/` | moteur : grille de mer, météo, physique, génération de colonnes, simulateur, graphe |
| `run.py` | calcul complet d'un scénario |
| `data/` | données du problème (CSV) et script d'import Neo4j (`import.cypher`) |
| `results/` | résultats calculés de chaque scénario |
| `tools/` | plan du jour, téléchargement météo, chargement Neo4j |

## Lancer en local

```bash
pip install -r requirements.txt
python app.py      # puis ouvrir http://127.0.0.1:8050
```

Variables d'environnement facultatives (pour l'assistant IA) : `NEO4J_URI`, `NEO4J_USER`, `NEO4J_PASSWORD`,
`GROQ_API_KEY`. Elles ne sont jamais écrites dans le code : en ligne, elles sont dans les réglages de Vercel et dans
les secrets du dépôt GitHub.

## Sources des données

- Prévisions de vagues : Open-Meteo Marine API ; semaine réelle : Copernicus Marine Service (Mediterranean Sea
  Waves).
- Côtes et masque terre-mer : `global-land-mask`.
- Ports, navires, carburants et réglementations (EU ETS, FuelEU Maritime, zones SECA) : données publiques
  rassemblées pour le projet (fichiers de `data/`).

## Références principales

1. Dantzig, G. B., & Wolfe, P. (1960). Decomposition principle for linear programs. *Operations Research*, 8(1).
2. Barnhart, C. et al. (1998). Branch-and-price: Column generation for solving huge integer programs.
   *Operations Research*, 46(3).
3. Lübbecke, M. E., & Desrosiers, J. (2005). Selected topics in column generation. *Operations Research*, 53(6).
4. Bellman, R. (1957). *Dynamic Programming*. Princeton University Press.
5. Dijkstra, E. W. (1959). A note on two problems in connexion with graphs. *Numerische Mathematik*, 1.
6. Mavrotas, G. (2009). Effective implementation of the ε-constraint method in multi-objective mathematical
   programming problems. *Applied Mathematics and Computation*, 213(2).
7. Charnes, A., & Cooper, W. W. (1959). Chance-constrained programming. *Management Science*, 6(1).

La liste complète (27 références) est dans le rapport du projet.

## Outils

Python, OR-Tools (GLOP, SCIP), NumPy, SciPy, pandas, Dash, Plotly, Dash Cytoscape, Neo4j, Vercel, GitHub Actions.
Le développement a été assisté par une IA (Claude, Anthropic) ; la part d'IA est déclarée dans le rendu du projet.
