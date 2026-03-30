# Rain-bot — Plan d'implémentation

Bot de trading automatique pour les marchés de précipitations mensuelles Polymarket.
**Bot entièrement séparé du Weather-bot (températures). Aucun fichier partagé.**

---

## 1. Marchés ciblés

### Structure Polymarket
- **Type** : précipitations totales mensuelles par ville
- **Format** : fourchettes de mm ou pouces (ex: "20-30mm", "3-4 inches", "<2 inches", "75mm+")
- **Résolution** : fin du mois (données finalisées sous 5-7 jours après clôture)
- **Ouverture** : ~1 semaine avant le début du mois

### Villes actives (9 marchés identifiés)

| Ville | Unité | Source résolution | URL officielle |
|-------|-------|-------------------|----------------|
| Seattle | pouces (2 déc.) | NOAA `wfo=sew` | `weather.gov/wrh/climate?wfo=sew` |
| NYC (Central Park) | pouces (2 déc.) | NOAA `wfo=okx` | `weather.gov/wrh/climate?wfo=okx` |
| London | mm (1 déc.) | Met Office Heathrow | `metoffice.gov.uk/.../heathrowdata.txt` |
| Hong Kong | mm (1 déc.) | HK Observatory | `weather.gov.hk/en/cis/climat.htm` |
| Seoul | mm (1 déc.) | KMA | `data.kma.go.kr/climate/RankState/...` |

**Marchés actifs constatés (mars/avril 2026)** :
- Seattle Mars + Avril
- NYC Mars + Avril
- London Mars + Avril
- Seoul Mars + Avril
- Hong Kong Avril

---

## 2. Analyse du biais Open-Meteo vs Sources officielles

### Résultats (14 mois, jan 2025 – fév 2026)

| Ville | Biais moyen | RMSE | Ratio OM/Officiel | Verdict |
|-------|------------|------|-------------------|---------|
| London | +17.1 mm | 20.9 mm | ×1.47 | 🔴 Fort biais |
| Seattle | +17.5 mm | 23.3 mm | ×1.31 | 🔴 Fort biais |
| NYC | +3.9 mm | 20.1 mm | ×1.09 | 🟡 Biais faible |
| HK | n/a | n/a | n/a | ⚪ À calibrer |
| Seoul | n/a | n/a | n/a | ⚪ À calibrer |

### Conclusion
- **Ne pas utiliser Open-Meteo archive comme proxy de résolution** : biais trop fort et trop variable.
- **Utiliser les sources officielles** pour l'accumulation passée (accès direct aux mêmes fichiers que la résolution).
- **Utiliser Open-Meteo ensemble avec correction** pour le forecast des jours restants.

### Facteurs de correction (Open-Meteo ensemble → mm réels)
```python
CORRECTION_FACTORS = {
    'London':    0.63,   # OM surestime de +47%
    'Seattle':   0.77,   # OM surestime de +30%
    'NYC':       0.91,   # quasi-neutre
    'Hong Kong': None,   # à calibrer
    'Seoul':     None,   # à calibrer
}
```

---

## 3. Modèle de probabilité

### Principe
```
P(fourchette [a, b]) = f(déjà_tombé + forecast_restant)

déjà_tombé   = scraping source officielle (exact, même source que résolution)
forecast_restant = Open-Meteo ensemble × correction_factor
```

### Calcul
```python
# 1. Accumulation réelle à date
actual_mm = fetch_official_accumulation(city, year, month, day_today)

# 2. Forecast ensemble pour jours restants
days_remaining = days_in_month - day_today
ensemble_daily = open_meteo_ensemble_precip(city, tomorrow, end_of_month)
# Shape: (n_members, days_remaining) → ex: (89, 10)

# 3. Appliquer facteur de correction
correction = CORRECTION_FACTORS.get(city, 1.0)
ensemble_daily *= correction

# 4. Distribution du total final
remaining_per_member = ensemble_daily.sum(axis=1)  # (n_members,)
total_distribution = actual_mm + remaining_per_member

# 5. Probabilité par fourchette
for bracket in market_brackets:
    p = len([t for t in total_distribution if bracket.low <= t < bracket.high]) / n_members
```

### Règle d'entrée — fenêtre optimale
| Jour du mois | Incertitude restante | Stratégie |
|---|---|---|
| 1-14 | Haute (>50% du total inconnu) | ❌ Ne pas trader |
| 15-20 | Moyenne — fenêtre d'entrée | ✅ Trader si edge |
| 21-25 | Faible — fenêtre optimale | ✅ Trader (confiance max) |
| 26+ | Très faible | ⚠️ Liquidité réduite sur les marchés |

**Règle absolue : entrée entre le jour 15 et le jour 25 uniquement.**

---

## 4. Sources de données pour l'accumulation réelle

### Seattle + NYC — NOAA GHCND (accès public)
```python
# Station IDs
NOAA_STATIONS = {
    'Seattle': 'USW00024233',
    'NYC':     'USW00094728',
}

# URL : fichier CSV.gz public, mis à jour quotidiennement
URL = "https://www.ncei.noaa.gov/pub/data/ghcn/daily/by_station/{station_id}.csv.gz"

# Parser PRCP (tenths of mm → mm)
# Format: STATION,DATE,ELEMENT,VALUE,MFLAG,QFLAG,SFLAG,OBS_TIME
# → summ days 1..today for current month
```

### London — Met Office Heathrow
```python
# Fichier texte brut mensuel (source de résolution directe)
URL = "https://www.metoffice.gov.uk/pub/data/weather/uk/climate/stationdata/heathrowdata.txt"

# Format: yyyy  mm  tmax  tmin  af  rain  sun  [Provisional]
# → regex: r'^(202\d)\s+(\d+)\s+[\d.]+\s+[\d.]+\s+[\d.]+\s+([\d.]+)'
# NB: données mensuelles seulement → mid-month tracking via source secondaire UK
# Source secondaire envisagée : Met Office DataPoint API (daily obs Heathrow)
```

### Hong Kong — HK Observatory
```python
# Page Daily Extract : données journalières disponibles en cours de mois
URL = "https://www.hko.gov.hk/en/cis/dailyExtract.htm?y={year}&m={month}"
# → AJAX/JS rendering → scraper avec requests ou parsing HTML dynamique
# Alternative : API HKO open data (endpoints à identifier lors du développement)
```

### Seoul — KMA (Korea Meteorological Administration)
```python
# Portal web avec form POST → difficile à scraper directement
# Plan B : Open-Meteo archive avec correction factor × KMA calibration
# À calibrer avec données KMA historiques lors du développement
URL = "https://data.kma.go.kr/climate/RankState/selectRankStatisticsDivisionList.do"
# Paramètres : classification=ground, region=Seoul, element=precipitation
```

---

## 5. Architecture technique

### Séparation complète du Weather-bot

```
/opt/weather-trader/     ← Temperature bot (inchangé)
/opt/rain-trader/        ← Rain bot (nouveau)
```

| Couche | Weather-bot | Rain-bot |
|---|---|---|
| Repo GitHub | `Alaggaer/Weather-bot` | `Alaggaer/Rain-bot` (à créer) |
| VPS path | `/opt/weather-trader/` | `/opt/rain-trader/` |
| Daemon service | `weather-trader.service` | `rain-trader.service` |
| Cockpit port | `5050` | `5051` |
| Logs | `/var/lib/weather-trader/` | `/var/lib/rain-trader/` |
| Config | `config.yaml` | `config.yaml` séparé |
| Overrides | `cockpit/overrides.json` | `cockpit/overrides.json` séparé |
| Capital | pool dédié | **100 USDC** |
| Telegram | bot existant | **bot séparé** |

### Structure des fichiers

```
rain-trader/
├── src/
│   ├── daemon.py                    # Boucle principale (quotidienne + mid-month check)
│   ├── run_analysis.py              # Pipeline principal precipitation
│   ├── precipitation_sources.py     # Scraping accumulation officielle (5 villes)
│   ├── precipitation_probability.py # P(fourchette) = f(actual + ensemble_remaining)
│   ├── precipitation_markets.py     # Détection marchés + parsing fourchettes Polymarket
│   ├── execution_engine.py          # Approve/reject (copié + adapté)
│   ├── risk_manager.py              # Garde-fous risque (copié + adapté)
│   ├── broker_polymarket.py         # Broker paper/real (copié identique)
│   ├── shadow_trading.py            # Shadow trades (copié + adapté)
│   ├── trade_tracker.py             # Journal trades
│   ├── oracle_resolver.py           # Résolution fin de mois
│   ├── telegram_notifier.py         # Alertes (bot Telegram séparé)
│   ├── strategy_calibration.py      # Seuils EV par ville (copié + adapté)
│   └── polymarket_fees.py           # Frais (copié identique)
├── cockpit/
│   ├── app.py                       # Flask UI port 5051
│   ├── templates/
│   └── overrides.json
├── config.yaml
├── .env                             # Secrets (jamais commité)
├── requirements.txt
└── README.md
```

---

## 6. Détection des marchés Polymarket

### Format des questions à parser
```
"Precipitation in London in March?"      → city=London, month=March
"Precipitation in Seattle in April?"     → city=Seattle, month=April
```

### Format des fourchettes (outcomes/tokens)
```
"20-30mm"     → low=20, high=30, unit=mm
"30-40mm"     → low=30, high=40, unit=mm
"3-4 inches"  → low=76.2, high=101.6, unit=mm (converted)
"<2 inches"   → low=0, high=50.8, unit=mm (converted)
"75mm+"       → low=75, high=inf, unit=mm
"140-150mm"   → low=140, high=150, unit=mm
```

### Regex de parsing
```python
import re

def parse_bracket(outcome_text: str) -> dict:
    text = outcome_text.strip()
    # Convert inches to mm if needed
    if 'inch' in text or '"' in text:
        multiplier = 25.4
    else:
        multiplier = 1.0
    # Patterns
    m = re.match(r'^<\s*([\d.]+)', text)       # "<2 inches"
    if m: return {'low': 0, 'high': float(m.group(1)) * multiplier}
    m = re.match(r'^([\d.]+)\+', text)         # "75mm+"
    if m: return {'low': float(m.group(1)) * multiplier, 'high': float('inf')}
    m = re.match(r'^([\d.]+)[-–]([\d.]+)', text)  # "20-30mm"
    if m: return {'low': float(m.group(1)) * multiplier, 'high': float(m.group(2)) * multiplier}
    return None
```

---

## 7. Configuration (config.yaml)

```yaml
trading:
  mode: paper               # paper / real
  capital: 100              # USDC
  max_position_size: 3      # USDC par trade
  min_position_size: 1
  max_daily_trades: 5       # marchés mensuels → volume faible
  max_open_positions_total: 8
  max_open_positions_per_city: 2  # mars + avril possible

  # Seuils edge/EV
  edge_threshold: 5.0       # % minimum d'edge
  min_adjusted_ev: 0.02

  # Fenêtre d'entrée mid-month
  entry_window_day_min: 15  # pas d'entrée avant le 15 du mois
  entry_window_day_max: 25  # pas d'entrée après le 25 du mois

  # Frais Polymarket (même structure que weather-bot)
  fees:
    fee_rate: 0.025
    exponent: 0.5
    maker_rebate: 0.25

  # Corrections biais Open-Meteo par ville
  om_correction_factors:
    London:    0.63
    Seattle:   0.77
    NYC:       0.91
    Hong Kong: 1.0    # à calibrer
    Seoul:     1.0    # à calibrer

cities:
  - name: Seattle
    lat: 47.6062
    lon: -122.3321
    timezone: America/Los_Angeles
    unit: inches
    noaa_station: USW00024233
    noaa_wfo: sew
  - name: NYC
    lat: 40.7829
    lon: -73.9654
    timezone: America/New_York
    unit: inches
    noaa_station: USW00094728
    noaa_wfo: okx
  - name: London
    lat: 51.4775
    lon: -0.4614
    timezone: Europe/London
    unit: mm
    source: metoffice_heathrow
  - name: Hong Kong
    lat: 22.3019
    lon: 114.1747
    timezone: Asia/Hong_Kong
    unit: mm
    source: hk_observatory
  - name: Seoul
    lat: 37.5665
    lon: 126.9780
    timezone: Asia/Seoul
    unit: mm
    source: kma_seoul

weather_sources:
  open_meteo_ensemble:
    weight: 0.80
    members: 89           # ECMWF + ICON pour EU/Asie, ECMWF + GFS pour Amériques
  wttr_in:
    weight: 0.20          # contrôle intraday

shadow_trading:
  enabled: true
  reasons:
    - below_strategy_calibration
    - entry_window_closed      # shadow même hors fenêtre pour calibration
    - bin_proximity_guard      # si implémenté pour précip
```

---

## 8. Daemon — cycle d'exécution

Contrairement au weather-bot (cycle toutes les 5-30 min), le rain-bot tourne **une fois par jour**.

```
Cycle quotidien (ex: 08h00 UTC) :
  1. Pour chaque ville active :
     a. Vérifier si on est dans la fenêtre d'entrée (jour 15-25)
     b. Fetcher l'accumulation officielle à date
     c. Fetcher le forecast ensemble pour jours restants
     d. Calculer P(fourchette) pour chaque outcome du marché
     e. Calculer edge, EV, Kelly
     f. Passer au risk manager → approuver ou shadow

  2. Notification Telegram si trade approuvé
  3. Résolution automatique des trades du mois précédent (si données finales dispo)
  4. Bilan quotidien Telegram à 22h
```

Pas de WebSocket nécessaire — les marchés mensuels ne bougent pas en temps réel.

---

## 9. Ce qui est DIFFÉRENT du Weather-bot

| Aspect | Weather-bot | Rain-bot |
|---|---|---|
| Horizon | 1 jour | 1 mois (cumul) |
| Fréquence cycle | Toutes les 5-30 min | 1 fois par jour |
| Données sources | Open-Meteo temp | Official gov APIs + Open-Meteo precip |
| Bins | 20+ bins °C | 3-5 fourchettes mm/pouces |
| Unités | °C uniforme | mm + pouces (conversion requise) |
| Entrée | N'importe quand | Jours 15-25 du mois uniquement |
| Résolution | J+0 soir | Fin de mois + 5-7 jours |
| WebSocket | Oui | Non nécessaire |
| Correction biais | Non | Oui (facteurs par ville) |
| Oracle résolution | Open-Meteo archive | Sources gov officielles |

---

## 10. Risques identifiés

| Risque | Sévérité | Mitigation |
|---|---|---|
| Biais OM London/Seattle | 🔴 Élevé | Correction × 0.63 / × 0.77 + source officielle pour accumulation |
| Liquidité faible (marchés mensuels) | 🟠 Moyen | min_fill_ratio strict, max_position_size bas (3 USDC) |
| Scraping gouvernemental fragile | 🟠 Moyen | Fallback Open-Meteo archive avec log d'alerte |
| HK/Seoul biais inconnu | 🟡 Faible | Commencer en shadow only, calibrer sur 3+ mois |
| Corrélation pluie inter-villes | 🟡 Faible | Pas d'exposition simultanée Seattle + NYC (même masse d'air) |
| Résolution tardive (données finales) | 🟡 Faible | Timeout Mai + source alternative acceptée par Polymarket |

---

## 11. Ordre d'implémentation

```
Étape 1 — Fondations (Jour 1)
  ✦ Créer repo GitHub Rain-bot
  ✦ Structure fichiers de base
  ✦ config.yaml avec les 5 villes
  ✦ .env.example

Étape 2 — Sources de données (Jour 1-2)
  ✦ precipitation_sources.py
      → fetch_noaa_ghcnd_accumulation(station, year, month)  Seattle + NYC
      → fetch_metoffice_accumulation(year, month)             London
      → fetch_hko_accumulation(year, month)                   HK (scraping)
      → fetch_kma_accumulation(year, month)                   Seoul (scraping)
  ✦ Tests unitaires par source

Étape 3 — Modèle probabiliste (Jour 2-3)
  ✦ precipitation_probability.py
      → get_ensemble_forecast(city, start, end)  Open-Meteo ensemble precip
      → apply_correction(ensemble, city)
      → calc_bracket_probs(actual_mm, ensemble_remaining, brackets)
  ✦ Tests sur données historiques (backtesting simple)

Étape 4 — Détection marchés + analyse (Jour 3-4)
  ✦ precipitation_markets.py
      → detect_precipitation_markets()  via Gamma API
      → parse_brackets(outcomes)
  ✦ run_analysis.py
      → pipeline complet analyse precipitation

Étape 5 — Exécution + Risk (Jour 4-5)
  ✦ Copier + adapter risk_manager.py, execution_engine.py, broker_polymarket.py
  ✦ Ajouter règle entry_window (jours 15-25)
  ✦ Shadow trading

Étape 6 — Daemon + Cockpit (Jour 5-6)
  ✦ daemon.py (cycle quotidien)
  ✦ Cockpit Flask port 5051
  ✦ Telegram notifier (bot séparé)

Étape 7 — Déploiement VPS
  ✦ /opt/rain-trader/
  ✦ rain-trader.service + rain-cockpit.service
  ✦ Tests paper pendant 1 mois complet avant real
```

---

## 12. Décisions prises

- ✅ Capital : 100 USDC (séparé du weather-bot)
- ✅ Telegram : bot séparé (token différent)
- ✅ Repos : séparés (aucun fichier partagé)
- ✅ Fenêtre d'entrée : jours 15-25 du mois uniquement
- ✅ Sources accumulation : officielles gov (pas Open-Meteo archive)
- ✅ Correction biais OM : par ville (London × 0.63, Seattle × 0.77, NYC × 0.91)
- ✅ HK + Seoul : démarrer en shadow only le temps de calibrer
- ✅ Cycle daemon : quotidien (pas de WS)
- ⏳ En attente : token Telegram bot rain, wallet USDC dédié
