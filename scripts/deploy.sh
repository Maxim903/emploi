#!/usr/bin/env bash
# Redéploie la collecte quotidienne sur Cloud Run (à lancer depuis la racine du dépôt).
# Construit l'image avec Cloud Build et met à jour la tâche ; la planification ne change pas.
set -euo pipefail
PROJECT=dev-ledeman
REGION=europe-west1
SA=job-collector@${PROJECT}.iam.gserviceaccount.com

gcloud run jobs deploy job-collector --source . --region "$REGION" --project "$PROJECT" \
  --service-account "$SA" --tasks 1 --max-retries 1 --task-timeout 3600s \
  --memory 1Gi --cpu 1 --args daily --labels app=job-collector --quiet
