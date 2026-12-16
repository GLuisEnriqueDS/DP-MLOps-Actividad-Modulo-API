# Actividad del Módulo · API de predicción en Google Cloud

API en **FastAPI** que lee datos desde **BigQuery**, aplica un **modelo de regresión lineal** de precios de casas y **agrega** (append) las predicciones con campos de auditoría a una tabla de BigQuery. La imagen se construye con **Cloud Build**, se guarda en **Artifact Registry** y corre **privada** en **Cloud Run** con una **Service Account personalizada**.

```text
BigQuery: selected_features ─┐
BigQuery: xtest ─────────────┼──► FastAPI en Cloud Run ──► BigQuery: predictions_audit (append)
linear_regression.joblib ────┘        ▲
                                 sa-predicciones (SA personalizada)
```

## Estructura

| Archivo | Qué es |
|---|---|
| `main.py` | La API (`GET /` y `POST /predict`) |
| `linear_regression.joblib` | Modelo entrenado (scikit-learn 1.4.2) sobre `log(SalePrice)` |
| `Dockerfile`, `requirements.txt` | Imagen del contenedor |
| `ejemplo_request.json` | Body de ejemplo con las variables dinámicas |
| `datos/` | `xtest.csv` y `selected_features.csv` para cargar a BigQuery |
| `tests/` | Pruebas con BigQuery simulado (`pytest`) |
| `comandos.md` | **Paso a paso del despliegue** (PowerShell) |

## Cómo cumple cada requisito

| Requisito | Implementación |
|---|---|
| `POST /predict` en Cloud Run, sin acceso público | `gcloud run deploy --no-allow-unauthenticated`; se invoca con `gcloud auth print-identity-token` y `roles/run.invoker` sobre el servicio |
| Variables dinámicas, nada hardcodeado | `project_id`, `dataset`, `features_table`, `input_table`, `output_table` llegan en el JSON; lo que no venga se toma de las variables de entorno de Cloud Run (`PROJECT_ID`, `DATASET`, `FEATURES_TABLE`, `INPUT_TABLE`, `OUTPUT_TABLE`) |
| Leer features y datos de entrada de BigQuery | `SELECT *` sobre ambas tablas; las columnas se filtran con la lista de features |
| Insertar sin reemplazar | Load job con `WRITE_APPEND`; cada ejecución lleva su `batch_id` |
| `load_date` en hora local | `datetime.now(ZoneInfo(TIMEZONE))` guardado como `DATETIME` (por defecto `America/Caracas`, configurable) |
| `creation_user` = SA que cargó | `SELECT SESSION_USER()` en BigQuery: devuelve la identidad que ejecuta los jobs |
| SA con permisos mínimos | `bigquery.jobUser` (proyecto) + `bigquery.dataViewer` (solo el dataset) + `bigquery.dataEditor` (solo la tabla de predicciones) |
| Sin credenciales en el código | No hay `.env` ni llaves JSON: en Cloud Run se usan las credenciales de la SA del servicio |

## Tabla de salida `predictions_audit`

| Columna | Tipo | Descripción |
|---|---|---|
| `batch_id` | STRING | Identificador de la ejecución |
| `input_table` | STRING | Tabla de entrada usada |
| `prediction_log` | FLOAT64 | Salida del modelo: `log(SalePrice)` |
| `prediction_price` | FLOAT64 | Precio estimado: `exp(prediction_log)` |
| `load_date` | DATETIME | Fecha y hora de carga en la zona horaria local |
| `creation_user` | STRING | Cuenta de servicio que ejecutó la carga |

## Ejemplo de request

```json
{
  "dataset": "house_prices",
  "features_table": "selected_features",
  "input_table": "xtest",
  "output_table": "predictions_audit"
}
```

Los nombres se validan con una lista blanca de caracteres (`[A-Za-z0-9_]`) antes de armar la consulta, para evitar inyección de SQL.
