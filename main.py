"""
API de predicción de precios de casas (Actividad del Módulo).

Flujo de POST /predict:
  1. Lee la lista de features desde una tabla de BigQuery.
  2. Lee los datos de entrada (x_test) desde otra tabla de BigQuery.
  3. Aplica el modelo de regresión lineal (linear_regression.joblib).
  4. Agrega los campos de auditoría load_date y creation_user.
  5. Inserta los resultados en la tabla de predicciones con WRITE_APPEND (nunca la reemplaza).

Nada está hardcodeado: proyecto, dataset y tablas salen del JSON del request y,
si no vienen, de las variables de entorno definidas en Cloud Run.
"""

import math
import os
import re
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
from fastapi import FastAPI, HTTPException
from google.api_core import exceptions as gexc
from google.cloud import bigquery
from joblib import load
from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Configuración (variables de entorno de Cloud Run)
# ---------------------------------------------------------------------------
MODEL_PATH = os.getenv("MODEL_PATH", "linear_regression.joblib")
TIMEZONE = os.getenv("TIMEZONE", "America/Caracas")
ZONA = ZoneInfo(TIMEZONE)  # falla al arrancar si la zona no existe: mejor que fallar en cada request

# Los nombres no se pueden pasar como parámetros de consulta en BigQuery, así que
# se validan con una lista blanca de caracteres para evitar inyección de SQL.
PATRON_PROYECTO = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
PATRON_NOMBRE = re.compile(r"^[A-Za-z0-9_]{1,1024}$")

# Esquema fijo de la tabla de predicciones (datos de negocio + auditoría)
ESQUEMA_SALIDA = [
    bigquery.SchemaField("batch_id", "STRING", description="Identificador de la ejecución"),
    bigquery.SchemaField("input_table", "STRING", description="Tabla de entrada usada"),
    bigquery.SchemaField("prediction_log", "FLOAT64", description="Salida del modelo: log(SalePrice)"),
    bigquery.SchemaField("prediction_price", "FLOAT64", description="Precio estimado: exp(prediction_log)"),
    bigquery.SchemaField("load_date", "DATETIME", description=f"Fecha y hora de carga ({TIMEZONE})"),
    bigquery.SchemaField("creation_user", "STRING", description="Cuenta que ejecutó la carga"),
]

app = FastAPI(title="API de predicción de precios de casas", version="1.0.0")
modelo = load(MODEL_PATH)

_cliente: bigquery.Client | None = None
_usuario: str | None = None


class PrediccionRequest(BaseModel):
    """Todos los campos son opcionales: lo que no venga se toma de las variables de entorno."""

    project_id: str | None = Field(None, examples=["datapath-mlops-enrique-guerra"])
    dataset: str | None = Field(None, examples=["house_prices"])
    features_table: str | None = Field(None, examples=["selected_features"])
    input_table: str | None = Field(None, examples=["xtest"])
    output_table: str | None = Field(None, examples=["predictions_audit"])


def cliente() -> bigquery.Client:
    global _cliente
    if _cliente is None:
        _cliente = bigquery.Client(project=os.getenv("PROJECT_ID") or None)
    return _cliente


def usuario_bigquery() -> str:
    """Cuenta con la que este servicio ejecuta los jobs en BigQuery.

    SESSION_USER() devuelve la identidad que corre la consulta: en Cloud Run es el
    correo de la Service Account personalizada; en local, tu usuario. Se calcula una vez.
    """
    global _usuario
    if _usuario is None:
        fila = next(iter(cliente().query("SELECT SESSION_USER() AS usuario").result()))
        _usuario = fila["usuario"]
    return _usuario


def resolver(valor: str | None, variable: str, patron: re.Pattern) -> str:
    """Toma el valor del request o, si no viene, el de la variable de entorno; y lo valida."""
    resultado = valor or os.getenv(variable)
    if not resultado:
        raise HTTPException(400, f"Falta '{variable.lower()}': envíalo en el JSON o define la variable {variable}.")
    if not patron.match(resultado):
        raise HTTPException(400, f"Nombre no válido para {variable.lower()}: {resultado!r}")
    return resultado


def leer_tabla(tabla: str) -> pd.DataFrame:
    return cliente().query(f"SELECT * FROM `{tabla}`").to_dataframe(create_bqstorage_client=False)


@app.get("/")
def index():
    return {"service": "predictor-casas-batch", "status": "ok", "timezone": TIMEZONE}


@app.post("/predict")
def predict(req: PrediccionRequest | None = None):
    req = req or PrediccionRequest()
    proyecto = resolver(req.project_id or cliente().project, "PROJECT_ID", PATRON_PROYECTO)
    dataset = resolver(req.dataset, "DATASET", PATRON_NOMBRE)
    t_features = f"{proyecto}.{dataset}.{resolver(req.features_table, 'FEATURES_TABLE', PATRON_NOMBRE)}"
    t_entrada = f"{proyecto}.{dataset}.{resolver(req.input_table, 'INPUT_TABLE', PATRON_NOMBRE)}"
    t_salida = f"{proyecto}.{dataset}.{resolver(req.output_table, 'OUTPUT_TABLE', PATRON_NOMBRE)}"

    try:
        # 1. Features: la tabla tiene una sola columna con los nombres (string_field_0 al cargar el CSV)
        df_features = leer_tabla(t_features)
        features = df_features.iloc[:, 0].astype(str).tolist()

        # 2. Datos de entrada
        x = leer_tabla(t_entrada)
        faltantes = [f for f in features if f not in x.columns]
        if faltantes:
            raise HTTPException(400, f"La tabla {t_entrada} no tiene estas features: {faltantes}")
        if x.empty:
            raise HTTPException(400, f"La tabla {t_entrada} está vacía.")

        # 3 y 4. Predicción (el modelo se entrenó con log(SalePrice))
        pred_log = modelo.predict(x[features])

        # Auditoría: hora local SIN zona (DATETIME) para que BigQuery la muestre tal cual
        ahora_local = datetime.now(ZONA).replace(tzinfo=None, microsecond=0)
        batch_id = str(uuid.uuid4())
        salida = pd.DataFrame({
            "batch_id": batch_id,
            "input_table": t_entrada,
            "prediction_log": pred_log.astype(float),
            "prediction_price": [round(math.exp(v), 2) for v in pred_log],
            "load_date": ahora_local,
            "creation_user": usuario_bigquery(),
        })

        # 5. Insertar SIN reemplazar: WRITE_APPEND.
        # CREATE_NEVER: la tabla ya existe (comandos.md, paso 3). Con el valor por defecto
        # (CREATE_IF_NEEDED) BigQuery exige bigquery.tables.create sobre TODO el dataset,
        # permiso que la SA no tiene a propósito (solo puede escribir en esta tabla).
        job_config = bigquery.LoadJobConfig(
            schema=ESQUEMA_SALIDA,
            write_disposition=bigquery.WriteDisposition.WRITE_APPEND,
            create_disposition=bigquery.CreateDisposition.CREATE_NEVER,
        )
        cliente().load_table_from_dataframe(salida, t_salida, job_config=job_config).result()

    except HTTPException:
        raise
    except gexc.NotFound as e:
        raise HTTPException(404, f"No encontrado en BigQuery: {e.message}") from e
    except gexc.Forbidden as e:
        raise HTTPException(403, f"La cuenta de servicio no tiene permiso: {e.message}") from e
    except Exception as e:  # noqa: BLE001 - se devuelve el detalle para depurar el laboratorio
        raise HTTPException(500, f"{type(e).__name__}: {e}") from e

    return {
        "message": "Predicciones generadas e insertadas en BigQuery (append).",
        "rows": int(len(salida)),
        "batch_id": batch_id,
        "input_table": t_entrada,
        "output_table": t_salida,
        "load_date": ahora_local.isoformat(sep=" "),
        "timezone": TIMEZONE,
        "creation_user": salida["creation_user"].iloc[0],
    }
