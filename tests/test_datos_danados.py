"""Una celda dañada en cualquier columna se rechaza o se informa; nunca detiene la carga."""

from __future__ import annotations

from dataclasses import fields, replace
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy import create_engine

from radar_cartera.extract import COLUMNS, RawData, SourceError, read_raw
from radar_cartera.kpis import compute_all
from radar_cartera.model import build_model
from radar_cartera.quality import validate_all
from radar_cartera.synthetic import SyntheticConfig, generate, write_raw
from radar_cartera.transform import clean_all, parse_datetimes, parse_money, scope_to_cut
from radar_cartera.warehouse import load

DAMAGE = {
    "vacio": None,
    "basura": "@@",
    "negativo": "-5",
    "fecha_imposible": "31/02/2026",
    "con_zona": "2026-10-05T10:00:00-05:00",
}


@pytest.fixture(scope="module")
def small_raw(tmp_path_factory: pytest.TempPathFactory) -> RawData:
    folder = tmp_path_factory.mktemp("raw")
    write_raw(generate(SyntheticConfig(clients=50, months=3)), folder)
    return read_raw(folder)


@pytest.mark.parametrize("dataset", [f.name for f in fields(RawData)])
def test_damaged_cells_never_stop_the_load(small_raw: RawData, dataset: str) -> None:
    """Cada columna se daña en una fila distinta; así una sola carga las prueba todas."""
    columns = COLUMNS["corte" if dataset == "cortes" else dataset]
    for kind, value in DAMAGE.items():
        frame = getattr(small_raw, dataset).copy()
        for position, column in enumerate(columns):
            frame[column] = frame[column].astype(object)
            frame.loc[frame.index[position], column] = value
        data = clean_all(replace(small_raw, **{dataset: frame}))
        cut = data.cortes["fecha_corte"].max().date()
        scoped, _ = scope_to_cut(data, cut)
        valid, _ = validate_all(scoped, cut)
        engine = create_engine("sqlite://")
        try:
            model = build_model(valid, cut)
            load(model, engine)
            compute_all(model)
        except Exception as error:  # pragma: no cover - solo si hay una regresión
            pytest.fail(f"{dataset} ({kind}): {type(error).__name__}: {error}")
        finally:
            engine.dispose()


def test_a_row_without_identifier_is_rejected(small_raw: RawData) -> None:
    clientes = small_raw.clientes.copy()
    clientes.loc[0, "id_cliente"] = None
    data = clean_all(replace(small_raw, clientes=clientes))

    _, quality = validate_all(data, data.cortes["fecha_corte"].max().date())

    rejected = quality.rejected_frame()
    assert (rejected["motivo"] == "cliente_duplicado").sum() == 1


def test_a_missing_column_is_explained(tmp_path: Path) -> None:
    write_raw(generate(SyntheticConfig(clients=50, months=3)), tmp_path)
    path = tmp_path / "gestores.csv"
    pd.read_csv(path, dtype=str).drop(columns="equipo").to_csv(path, index=False)

    with pytest.raises(SourceError, match=r"gestores\.csv le faltan columnas: equipo"):
        read_raw(tmp_path)


def test_a_csv_with_bom_is_read(tmp_path: Path) -> None:
    write_raw(generate(SyntheticConfig(clients=50, months=3)), tmp_path)
    path = tmp_path / "gestores.csv"
    path.write_text(path.read_text(encoding="utf-8"), encoding="utf-8-sig")

    assert "id_gestor" in read_raw(tmp_path).gestores.columns


def test_datetimes_with_zone_are_converted_to_colombian_time() -> None:
    values = pd.Series(["2026-10-05 10:00", "2026-10-05T15:00:00Z", "2026-10-05T10:00:00-05:00"])

    assert parse_datetimes(values).tolist() == [pd.Timestamp("2026-10-05 10:00")] * 3


def test_a_foreign_money_format_is_not_misread() -> None:
    parsed = parse_money(pd.Series(["1,234.50", "$ 1.234,50"], dtype=object))

    assert pd.isna(parsed.iloc[0])
    assert parsed.iloc[1] == 1234.5
