# Collecte d'offres d'emploi → BigQuery

Collecte les offres d'emploi publiées sur le web et les centralise dans
`dev-ledeman.job_offers` (région EU).

| Collecteur | Source(s) BigQuery | Accès | Clés |
|---|---|---|---|
| `france_travail` | `france_travail` | API officielle Offres d'emploi v2 | `FT_CLIENT_ID`, `FT_CLIENT_SECRET` |
| `google_jobs` | `google_jobs` | SerpApi (Google n'a pas d'API Google Jobs) | `SERPAPI_KEY` |
| `adzuna` | `adzuna` | API officielle Adzuna | `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` |
| `ats` | `career_sites`, `agencies` | flux JSON publics des logiciels de recrutement (Greenhouse, Lever, SmartRecruiters, Recruitee, Workable, Workday) | aucune |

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

## Entreprises surveillées (`dev-ledeman.company_watch`)

| Objet | Rôle |
|---|---|
| `watched_companies` | entreprises et cabinets suivis : **pays du siège (`country`, ISO alpha-2, obligatoire)**, ville, site, page carrières, ATS, priorité, étiquettes |
| `countries` | référentiel de 70 pays (nom français/anglais, continent, membre UE) |
| `v_watched_companies` | entreprises + nom du pays + `country_is_valid` + nombre d'offres actives / nouvelles sur 30 jours |
| `v_watched_offers` | toutes les offres des entreprises surveillées, toutes sources confondues |
| `company_id(name)` | fonction SQL : même identifiant que le collecteur, ce qui relie entreprise et offres |

Ajouter une entreprise :

```sql
INSERT INTO `dev-ledeman.company_watch.watched_companies`
  (company_id, name, country, city, website, careers_url,
   is_recruitment_agency, ats_provider, ats_board_id, priority, tags, is_active)
VALUES
  (`dev-ledeman.company_watch.company_id`('Datadog'), 'Datadog', 'US', 'New York',
   'https://www.datadoghq.com', 'https://careers.datadoghq.com',
   FALSE, 'greenhouse', 'datadog', 2, ['concurrent'], TRUE);
```

Les lignes actives avec `ats_provider` et `ats_board_id` sont lues automatiquement par le
collecteur `ats`. Sans ATS, l'entreprise reste suivie via ses offres trouvées sur France Travail,
Google Jobs et Adzuna (jointure par `company_id`).

Importer les plus gros employeurs français (registre officiel SIRENE / RNE) :

```bash
python scripts/import_top_employers.py --limit 500 --dry-run   # aperçu dans data/top_employers_fr.jsonl
python scripts/import_top_employers.py --limit 500             # ajoute ceux qui manquent
```

Contrôler les codes pays saisis :

```sql
SELECT name, country FROM `dev-ledeman.company_watch.v_watched_companies` WHERE NOT country_is_valid;
```

### Workday

Le fournisseur `workday` est en place (`ats_provider = 'workday'`, `ats_board_id = 'tenant/site'`,
`ats_region = 'wd3'`), avec filtre pays et fiches détaillées. **Il n'est activé pour aucune entreprise** :
Workday protège ses pages par un défi anti-robots Cloudflare qui bloque les accès automatisés
depuis les serveurs cloud (réponse 429 `cf-mitigated: challenge`). Ce défi n'est pas contourné.
Les pages carrières Workday des groupes surveillés sont dans `watched_companies.careers_url` ;
leurs offres restent couvertes par France Travail et Google Jobs.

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

## Collecte quotidienne (Google Cloud)

| Élément | Valeur |
|---|---|
| Tâche Cloud Run | `job-collector`, région `europe-west1`, commande `daily` (collecte puis expiration) |
| Planification | Cloud Scheduler `job-collector-daily`, tous les jours à 6 h 47 (Europe/Paris) |
| Compte de service | `job-collector@dev-ledeman.iam.gserviceaccount.com` : `bigquery.jobUser` (projet), écriture sur `job_offers`, lecture sur `company_watch`, `run.invoker` sur la tâche |
| Journaux | Cloud Logging, et la table `job_offers.scrape_runs` |

Redéployer après une modification du code : `./scripts/deploy.sh`.
Lancer une collecte tout de suite : `gcloud run jobs execute job-collector --region europe-west1`.

### Ajouter les clés d'API

Les sources sans clé sont ignorées. Créez les secrets dans la console Google Cloud
(Security → Secret Manager), pour que les valeurs ne passent ni par le terminal ni par un chat :

| Secret | Variable |
|---|---|
| `ft-client-id`, `ft-client-secret` | `FT_CLIENT_ID`, `FT_CLIENT_SECRET` |
| `adzuna-app-id`, `adzuna-app-key` | `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` |
| `serpapi-key` | `SERPAPI_KEY` |

Puis donnez l'accès au compte de service et branchez-les sur la tâche (exemple France Travail) :

```bash
for s in ft-client-id ft-client-secret; do
  gcloud secrets add-iam-policy-binding $s --project dev-ledeman \
    --member serviceAccount:job-collector@dev-ledeman.iam.gserviceaccount.com \
    --role roles/secretmanager.secretAccessor
done
gcloud run jobs update job-collector --region europe-west1 --project dev-ledeman \
  --update-secrets FT_CLIENT_ID=ft-client-id:latest,FT_CLIENT_SECRET=ft-client-secret:latest
```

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
sql/schema.sql         création du dataset job_offers (peut être relancé sans risque)
sql/company_watch.sql  création du dataset company_watch (peut être relancé sans risque)
scripts/               import des employeurs, alias, recherche d'ATS, déploiement
data/                  dernière liste importée
tests/
```
