# Comandos · Actividad del Módulo (PowerShell)

Todo se ejecuta en **PowerShell de VS Code**, desde la carpeta del proyecto. Un comando por línea: no pegues comandos de bash con `\`.

| Paso | Qué haces |
|:---:|---|
| 1 | Variables y configuración `datapath` de gcloud |
| 2 | APIs y datos en BigQuery (`xtest`, `selected_features`) |
| 3 | Tabla de predicciones con auditoría |
| 4 | Service Account con permisos mínimos |
| 5 | Imagen con Cloud Build y despliegue privado en Cloud Run |
| 6 | Llamada con Identity Token y verificación en BigQuery |
| 7 | Capturas y entrega |
| 8 | Limpieza |

---

## 1. Variables (una vez por terminal)

```powershell
cd "H:\Mi unidad\Datapath\ml_ops\DP-MLOps-Actividad-Modulo-API"
$env:CLOUDSDK_ACTIVE_CONFIG_NAME = "datapath"   # solo esta terminal; tu default sigue siendo Claro

$PROJECT_ID = "datapath-mlops-enrique-guerra"
$REGION     = "us-central1"
$REPO       = "ml-repo"
$SERVICE    = "predictor-casas-actividad"
$DATASET    = "house_prices"
$OUTPUT     = "predictions_audit"
$TIMEZONE   = "America/Caracas"
$SA_NAME    = "sa-predicciones"
$SA_EMAIL   = "$SA_NAME@$PROJECT_ID.iam.gserviceaccount.com"
$IMAGE      = "$REGION-docker.pkg.dev/$PROJECT_ID/$REPO/${SERVICE}:latest"
$USER_EMAIL = gcloud config get-value account
```

Verificar:

```powershell
gcloud config list
$IMAGE
```

Debe mostrar tu cuenta de Datapath (gmail) y `project = datapath-mlops-enrique-guerra`. Si sale la cuenta de Claro, **detente**: revisa `gcloud config configurations describe datapath`.

---

## 2. APIs y datos

```powershell
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com bigquery.googleapis.com iam.googleapis.com
```

¿Siguen las tablas de la Sesión 1?

```powershell
bq ls "${PROJECT_ID}:$DATASET"
```

Si **no** aparecen `xtest` y `selected_features`, cárgalas (si ya existen, sáltate este bloque):

```powershell
bq --location=US mk --dataset "${PROJECT_ID}:$DATASET"
foreach ($t in "xtest","selected_features") { bq load --replace --source_format=CSV --skip_leading_rows=1 --autodetect "${PROJECT_ID}:$DATASET.$t" "datos\$t.csv" }
```

Verificar (deben salir 146 filas y 35 features):

```powershell
bq query --use_legacy_sql=false "SELECT (SELECT COUNT(*) FROM $DATASET.xtest) AS filas_xtest, (SELECT COUNT(*) FROM $DATASET.selected_features) AS n_features"
```

---

## 3. Tabla de predicciones

Se crea **antes** del despliegue para dar permiso de escritura solo sobre ella (paso 4).

```powershell
bq mk --table --description "Predicciones de precio de casas con auditoria" "${PROJECT_ID}:$DATASET.$OUTPUT" "batch_id:STRING,input_table:STRING,prediction_log:FLOAT64,prediction_price:FLOAT64,load_date:DATETIME,creation_user:STRING"
bq show --schema --format=prettyjson "${PROJECT_ID}:$DATASET.$OUTPUT"
```

> Se usa una tabla nueva (`predictions_audit`) porque la `predictions` de la Sesión 1 tiene otro esquema (solo `prediction`).

---

## 4. Service Account con permisos mínimos

```powershell
gcloud iam service-accounts create $SA_NAME --display-name "API prediccion casas (Cloud Run)"
gcloud iam service-accounts list --filter="email:$SA_EMAIL"
```

| Permiso | Dónde | Para qué |
|---|---|---|
| `roles/bigquery.jobUser` | Proyecto | Ejecutar jobs (consultas y la carga) |
| `roles/bigquery.dataViewer` | Solo el dataset `house_prices` | Leer `xtest` y `selected_features` |
| `roles/bigquery.dataEditor` | Solo la tabla `predictions_audit` | Insertar las predicciones |

```powershell
gcloud projects add-iam-policy-binding $PROJECT_ID --member "serviceAccount:$SA_EMAIL" --role roles/bigquery.jobUser --condition None --format none
```

Los otros dos permisos se dan con SQL (DCL de BigQuery), sobre el dataset y la tabla:

```powershell
bq query --use_legacy_sql=false "GRANT ``roles/bigquery.dataViewer`` ON SCHEMA ``$PROJECT_ID.$DATASET`` TO 'serviceAccount:$SA_EMAIL'"
bq query --use_legacy_sql=false "GRANT ``roles/bigquery.dataEditor`` ON TABLE ``$PROJECT_ID.$DATASET.$OUTPUT`` TO 'serviceAccount:$SA_EMAIL'"
```

> En PowerShell el acento grave se escribe doble (` `` `) dentro de comillas dobles: BigQuery recibe uno solo.
> Si falla con `Service account ... does not exist`, IAM aún no propagó la cuenta nueva: espera 1 minuto y repite.

Verificar:

```powershell
gcloud projects get-iam-policy $PROJECT_ID --flatten="bindings[].members" --filter="bindings.members:serviceAccount:$SA_EMAIL" --format="table(bindings.role)"
bq get-iam-policy --format=prettyjson "${PROJECT_ID}:$DATASET.$OUTPUT"
```

---

## 5. Imagen y despliegue privado

Repositorio (si ya existe de la Sesión 1, da error "already exists": es inofensivo):

```powershell
gcloud artifacts repositories create $REPO --repository-format=docker --location=$REGION
```

Construir con **Cloud Build** y guardar en **Artifact Registry** (desde la carpeta del proyecto, la que tiene el `Dockerfile`):

```powershell
gcloud builds submit --tag $IMAGE
```

Desplegar en **Cloud Run**, privado y con la Service Account personalizada:

```powershell
gcloud run deploy $SERVICE --image $IMAGE --region $REGION --service-account $SA_EMAIL --no-allow-unauthenticated --memory 1Gi --max-instances 1 --set-env-vars "PROJECT_ID=$PROJECT_ID,DATASET=$DATASET,FEATURES_TABLE=selected_features,INPUT_TABLE=xtest,OUTPUT_TABLE=$OUTPUT,TIMEZONE=$TIMEZONE"
```

Verificar la identidad del servicio:

```powershell
gcloud run services describe $SERVICE --region $REGION --format "value(spec.template.spec.serviceAccountName)"
```

Debe mostrar `sa-predicciones@datapath-mlops-enrique-guerra.iam.gserviceaccount.com`.

---

## 6. Probar con Identity Token

```powershell
$URL = gcloud run services describe $SERVICE --region $REGION --format "value(status.url)"
$URL
```

**Sin token** (debe fallar con 403, el servicio no acepta llamadas anónimas):

```powershell
curl.exe -i -X POST "$URL/predict"
```

Dar permiso de invocación a tu usuario **solo sobre el servicio**:

```powershell
gcloud run services add-iam-policy-binding $SERVICE --region $REGION --member "user:$USER_EMAIL" --role roles/run.invoker --format none
```

**Con token**, usando las variables de entorno de Cloud Run (body vacío):

```powershell
$TOKEN = gcloud auth print-identity-token
$H = @{ Authorization = "Bearer $TOKEN" }
Invoke-RestMethod "$URL/predict" -Method Post -Headers $H
```

**Con token**, pasando las tablas en el JSON (variables dinámicas):

```powershell
$BODY = Get-Content ejemplo_request.json -Raw
Invoke-RestMethod "$URL/predict" -Method Post -Headers $H -ContentType "application/json" -Body $BODY
```

Respuesta esperada (cada llamada **agrega** 146 filas):

```text
message       : Predicciones generadas e insertadas en BigQuery (append).
rows          : 146
output_table  : datapath-mlops-enrique-guerra.house_prices.predictions_audit
load_date     : 2026-12-06 17:05:12
timezone      : America/Caracas
creation_user : sa-predicciones@datapath-mlops-enrique-guerra.iam.gserviceaccount.com
```

Verificar en BigQuery que **no se reemplazó** (dos ejecuciones = dos `batch_id`, 292 filas):

```powershell
bq query --use_legacy_sql=false "SELECT batch_id, load_date, creation_user, COUNT(*) AS filas, ROUND(AVG(prediction_price)) AS precio_promedio FROM $DATASET.$OUTPUT GROUP BY 1,2,3 ORDER BY load_date"
```

> El token caduca en ~1 hora: si ves `401`, vuelve a generar `$TOKEN` y `$H`.
> Swagger (`$URL/docs`) no abre en el navegador porque el servicio es privado: es lo esperado.

---

## 7. Capturas y entrega

**Captura de Cloud Run** (nombre del servicio, región y correo de la Service Account):

```powershell
Start-Process "https://console.cloud.google.com/run/detail/$REGION/$SERVICE/security?project=$PROJECT_ID"
```

En la pestaña **Seguridad** se ve la cuenta de servicio, y arriba el nombre y la región. Capturas extra recomendadas: la tabla `predictions_audit` en BigQuery con `load_date` y `creation_user`, y el `403` sin token.

**Zip del proyecto** (sin `.env` ni llaves; este proyecto no usa ninguna):

```powershell
Compress-Archive -Force -DestinationPath "..\Actividad-Modulo-API.zip" -Path main.py, Dockerfile, requirements.txt, linear_regression.joblib, ejemplo_request.json, README.md, comandos.md, .dockerignore, .gcloudignore, .gitignore, pytest.ini, tests, datos
```

---

## 8. Limpieza (cuando ya te califiquen)

```powershell
gcloud run services delete $SERVICE --region $REGION
gcloud projects remove-iam-policy-binding $PROJECT_ID --member "serviceAccount:$SA_EMAIL" --role roles/bigquery.jobUser --condition None --format none
gcloud iam service-accounts delete $SA_EMAIL
bq rm -t "${PROJECT_ID}:$DATASET.$OUTPUT"
gcloud artifacts docker images delete $IMAGE --delete-tags
```

> El dataset `house_prices` y el repositorio `ml-repo` vienen de la Sesión 1: bórralos solo si ya no los usas.

---

## Solución de problemas

| Síntoma | Causa probable | Qué hacer |
|---|---|---|
| `403` **sin** token | Esperado: el servicio es privado | Usa el token del paso 6 |
| `403` **con** token | Falta `run.invoker` para tu usuario | Repite el `add-iam-policy-binding` del paso 6 y espera 1 min |
| `401` | Token caducado o ausente | Genera `$TOKEN` de nuevo |
| `{"detail":"La cuenta de servicio no tiene permiso..."}` | Falta un rol del paso 4, o aún no propaga | Revisa con los comandos de verificación del paso 4 |
| 403/404 al usar otro `output_table` en el JSON | Esperado: la API no crea tablas (`CREATE_NEVER`) y la SA solo puede escribir en `predictions_audit` | Crea la tabla con el `bq mk` del paso 3 y repite el `GRANT ... ON TABLE` para ella |
| `Permission bigquery.tables.create denied on dataset` | Imagen vieja, anterior al arreglo `CREATE_NEVER` | Vuelve a construir y desplegar (paso 5) |
| `404 No encontrado en BigQuery` | Nombre de tabla/dataset mal escrito | Revisa `bq ls` |
| `PERMISSION_DENIED: iam.serviceaccounts.actAs` al desplegar | Tu usuario no puede "actuar como" la SA | `gcloud iam service-accounts add-iam-policy-binding $SA_EMAIL --member "user:$USER_EMAIL" --role roles/iam.serviceAccountUser` |
| `Container failed to start` | Error al arrancar (p. ej. `TIMEZONE` inválida) | `gcloud run services logs read $SERVICE --region $REGION --limit 50` |
| Sale la cuenta de Claro | Abriste otra terminal | Vuelve a correr el bloque del paso 1 |

## Pruebas locales (opcional, sin tocar GCP)

```powershell
uv venv "$HOME\.venvs\actividad-modulo-api" --python 3.11
uv pip install --python "$HOME\.venvs\actividad-modulo-api\Scripts\python.exe" -r requirements.txt pytest httpx
& "$HOME\.venvs\actividad-modulo-api\Scripts\python.exe" -m pytest -q
```
