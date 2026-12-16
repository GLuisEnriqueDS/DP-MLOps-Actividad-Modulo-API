"""Pruebas locales de la API con BigQuery simulado (no toca GCP).

Uso:  python -m pytest -q   (desde la raíz del proyecto)
"""

from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from google.api_core import exceptions as gexc
from google.cloud import bigquery

import main

DATOS = Path(__file__).resolve().parents[1] / "datos"
SA = "sa-predicciones@proyecto-prueba.iam.gserviceaccount.com"


class BigQueryFalso:
    """Imita lo mínimo de bigquery.Client que usa main.py."""

    def __init__(self):
        self.project = "proyecto-prueba"
        self.consultas: list[str] = []
        self.cargas: list[tuple[pd.DataFrame, str, bigquery.LoadJobConfig]] = []
        # Igual que en BigQuery: selected_features cargado con skip_leading_rows=1 -> string_field_0
        feats = pd.read_csv(DATOS / "selected_features.csv")
        self.tablas = {
            "selected_features": feats.rename(columns={"0": "string_field_0"}),
            "xtest": pd.read_csv(DATOS / "xtest.csv"),
        }

    def query(self, sql):
        self.consultas.append(sql)
        job = MagicMock()
        if "SESSION_USER" in sql:
            job.result.return_value = [{"usuario": SA}]
            return job
        nombre = sql.split("`")[1].split(".")[-1]
        if nombre not in self.tablas:
            raise gexc.NotFound(f"Table {nombre} not found")
        job.to_dataframe.return_value = self.tablas[nombre].copy()
        return job

    def load_table_from_dataframe(self, df, tabla, job_config):
        self.cargas.append((df, tabla, job_config))
        return MagicMock()


@pytest.fixture
def bq(monkeypatch):
    falso = BigQueryFalso()
    monkeypatch.setattr(main, "_cliente", falso)
    monkeypatch.setattr(main, "_usuario", None)
    for var, valor in {
        "PROJECT_ID": "proyecto-prueba",
        "DATASET": "house_prices",
        "FEATURES_TABLE": "selected_features",
        "INPUT_TABLE": "xtest",
        "OUTPUT_TABLE": "predictions_audit",
    }.items():
        monkeypatch.setenv(var, valor)
    return falso


@pytest.fixture
def api():
    return TestClient(main.app)


def test_predict_con_variables_de_entorno(api, bq):
    r = api.post("/predict")
    assert r.status_code == 200, r.text
    cuerpo = r.json()
    assert cuerpo["rows"] == 146
    assert cuerpo["output_table"] == "proyecto-prueba.house_prices.predictions_audit"
    assert cuerpo["creation_user"] == SA

    df, tabla, config = bq.cargas[0]
    assert config.write_disposition == bigquery.WriteDisposition.WRITE_APPEND
    assert config.create_disposition == bigquery.CreateDisposition.CREATE_NEVER
    assert list(df.columns) == [c.name for c in main.ESQUEMA_SALIDA]
    assert (df["creation_user"] == SA).all()
    assert df["load_date"].iloc[0].tzinfo is None  # DATETIME local, sin zona
    # El modelo predice log(SalePrice): ~11-13; el precio queda en decenas/cientos de miles
    assert df["prediction_log"].between(10, 14).all()
    assert df["prediction_price"].between(20_000, 1_500_000).all()


def test_json_tiene_prioridad_sobre_entorno(api, bq):
    bq.tablas["mi_entrada"] = bq.tablas["xtest"].head(5)
    r = api.post("/predict", json={"input_table": "mi_entrada", "output_table": "otra_salida"})
    assert r.status_code == 200, r.text
    assert r.json()["rows"] == 5
    assert bq.cargas[0][1] == "proyecto-prueba.house_prices.otra_salida"


def test_rechaza_nombres_con_inyeccion(api, bq):
    r = api.post("/predict", json={"input_table": "xtest` ; DROP TABLE x; --"})
    assert r.status_code == 400
    assert bq.cargas == []


def test_falta_configuracion(api, bq, monkeypatch):
    monkeypatch.delenv("DATASET")
    r = api.post("/predict")
    assert r.status_code == 400
    assert "DATASET" in r.json()["detail"]


def test_tabla_inexistente_da_404(api, bq):
    r = api.post("/predict", json={"input_table": "no_existe"})
    assert r.status_code == 404


def test_feature_faltante_da_400(api, bq):
    bq.tablas["xtest"] = bq.tablas["xtest"].drop(columns=["LotArea"])
    r = api.post("/predict")
    assert r.status_code == 400
    assert "LotArea" in r.json()["detail"]


def test_dos_llamadas_hacen_dos_appends(api, bq):
    assert api.post("/predict").status_code == 200
    assert api.post("/predict").status_code == 200
    assert len(bq.cargas) == 2
    assert bq.cargas[0][0]["batch_id"].iloc[0] != bq.cargas[1][0]["batch_id"].iloc[0]
    # SESSION_USER se consulta una sola vez
    assert sum("SESSION_USER" in q for q in bq.consultas) == 1
