# Collecte d'offres d'emploi → BigQuery

Collecte les offres d'emploi publiées sur le web et les centralise dans
`dev-ledeman.job_offers` (région EU).

| Collecteur | Source(s) BigQuery | Accès | Clés |
|---|---|---|---|
| `france_travail` | `france_travail` | API officielle Offres d'emploi v2 | `FT_CLIENT_ID`, `FT_CLIENT_SECRET` |
| `google_jobs` | `google_jobs` | SerpApi (Google n'a pas d'API Google Jobs) | `SERPAPI_KEY` |
| `adzuna` | `adzuna` | API officielle Adzuna | `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` |
| `ats` | `career_sites`, `agencies` | flux JSON publics des logiciels de recrutement (Greenhouse, Lever, SmartRecruiters, Recruitee, Workable) | aucune |

**LinkedIn, Indeed, Welcome to the Jungle, APEC, HelloWork** : pas de collecte directe,
leurs conditions d'utilisation interdisent le scraping et ils n'ont pas d'API publique.
Leurs offres arrivent via Google Jobs et Adzuna. Pour Google Jobs, le site d'origine est
dans `raw_payload` :

```sql
SELECT JSON_VALUE(raw_payload, '$.via') AS site_origine, COUNT(*) AS offres
FROM `dev-ledeman.job_offers.offers`
WHERE source_id = 'google_jobs'
GROUP BY 1 ORDER BY 2 DESC;
```

## Obtenir les clés

- **France Travail** (gratuit) : créer un compte sur https://francetravail.io, puis
  « Mes applications » → créer une application → ajouter l'API **Offres d'emploi v2**.
- **Adzuna** (gratuit) : https://developer.adzuna.com → *Register*.
- **SerpApi** (100 recherches/mois gratuites, puis payant) : https://serpapi.com.

## Installation et lancement

```bash
pip install -r requirements.txt
gcloud auth application-default login     # ou un compte de service sur Cloud Run
export FT_CLIENT_ID=... FT_CLIENT_SECRET=...

python -m collector run --dry-run                    # collecte sans écrire
python -m collector run                              # toutes les sources de config.yaml
python -m collector run --source france_travail      # une seule source
python -m collector expire                           # passe en 'expired' les offres non revues
```

Les recherches, les entreprises suivies et les délais d'expiration se règlent dans `config.yaml`.

## Fonctionnement

À chaque collecte et pour chaque source :

1. les offres sont normalisées : contrat (CDI, CDD, intérim, freelance, alternance, stage),
   télétravail, niveau, famille de métier, salaire (min/max/devise/période), région,
   intitulé normalisé, entreprise ;
2. elles sont chargées dans une table temporaire (load job, pas de streaming) ;
3. un script SQL :
   - ajoute à `offer_snapshots` les offres nouvelles, modifiées ou revenues en ligne ;
   - met à jour `companies` et `offers` (`first_seen_at` conservé, `last_seen_at` rafraîchi) ;
   - marque `removed` les offres disparues **quand le périmètre a été lu en entier** :
     recherche France Travail sans filtre de date et sous 3 150 résultats, tableau ATS
     d'une entreprise ;
   - écrit une ligne dans `scrape_runs` (trouvées / nouvelles / modifiées / retirées).

Pour Google Jobs et Adzuna, la lecture est partielle (pages limitées) : on ne peut pas
savoir si une offre a disparu. La commande `expire` les passe donc en `expired` après N jours
sans être revues (`expire_after_days`).

`duplicate_group_id` regroupe la même offre vue sur plusieurs sources
(entreprise + intitulé normalisé + ville).

## Tests

```bash
python -m pytest -q                  # tests unitaires, sans réseau
python tests/integration_bq.py       # bout en bout sur un dataset jetable, supprimé à la fin
```

## Fichiers

```
collector/
  __main__.py          ligne de commande
  models.py            modèle Offer commun
  normalize.py         normalisation (salaire, contrat, télétravail, régions...)
  http.py              client HTTP avec réessais
  bq.py                écriture BigQuery (staging + MERGE)
  sources/             un module par collecteur
config.yaml            recherches et entreprises suivies
sql/schema.sql         création du dataset (peut être relancé sans risque)
tests/
```
