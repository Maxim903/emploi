#!/usr/bin/env bash
# Branche sur la tâche Cloud Run les secrets déjà créés dans Secret Manager.
# Ne lit jamais leur valeur : seuls les noms sont listés, et Cloud Run les injecte
# lui-même au démarrage (dernière version de chaque secret).
#
# Secrets attendus (créez ceux dont vous disposez dans la console Secret Manager) :
#   ft-client-id, ft-client-secret   -> France Travail
#   adzuna-app-id, adzuna-app-key    -> Adzuna
#   serpapi-key                      -> Google Jobs (SerpApi)
# Un secret absent est ignoré : la source correspondante reste en attente.
# Relancez le script après avoir ajouté un secret.
set -euo pipefail
unset CLOUDSDK_AUTH_ACCESS_TOKEN

PROJECT=dev-ledeman
REGION=europe-west1
JOB=job-collector
SA=job-collector@${PROJECT}.iam.gserviceaccount.com

declare -A ENV_FOR=(
  [ft-client-id]=FT_CLIENT_ID
  [ft-client-secret]=FT_CLIENT_SECRET
  [adzuna-app-id]=ADZUNA_APP_ID
  [adzuna-app-key]=ADZUNA_APP_KEY
  [serpapi-key]=SERPAPI_KEY
)

existing=$(gcloud secrets list --project "$PROJECT" --format='value(name)' | sed 's#.*/##')
mapping=()
for secret in "${!ENV_FOR[@]}"; do
  if grep -qx "$secret" <<<"$existing"; then
    gcloud secrets add-iam-policy-binding "$secret" --project "$PROJECT" \
      --member "serviceAccount:$SA" --role roles/secretmanager.secretAccessor --quiet >/dev/null
    mapping+=("${ENV_FOR[$secret]}=${secret}:latest")
    echo "branché : $secret -> ${ENV_FOR[$secret]}"
  else
    echo "absent  : $secret (ignoré)"
  fi
done

if [ ${#mapping[@]} -eq 0 ]; then
  echo "Aucun secret trouvé dans Secret Manager : rien à brancher."
  exit 0
fi

gcloud run jobs update "$JOB" --region "$REGION" --project "$PROJECT" \
  --update-secrets "$(IFS=,; echo "${mapping[*]}")" --quiet
echo "Tâche $JOB mise à jour (${#mapping[@]} secret(s)). Prochaine collecte : demain matin, ou lancez :"
echo "  gcloud run jobs execute $JOB --region $REGION --project $PROJECT"
