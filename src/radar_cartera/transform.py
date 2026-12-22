"""Limpieza y estandarización de datos crudos. Funciones puras y vectorizadas."""

from __future__ import annotations

import unicodedata
from dataclasses import fields
from datetime import date

import numpy as np
import pandas as pd

from radar_cartera.domain import BUCKET_EDGES, BUCKETS, CIUDADES, RESULTADOS
from radar_cartera.extract import RawData


def _strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


_RESULTADOS_CANON = {_strip_accents(r).casefold(): r for r in RESULTADOS}
_CIUDADES_CANON = {**CIUDADES, **{_strip_accents(v).casefold(): v for v in CIUDADES.values()}}
# Monto con punto de miles y coma decimal opcional: '150.000', '-1.234.567,5'.
_MILES_CO = r"\s*-?\s*\d{1,3}(?:\.\d{3})+(?:,\d+)?\s*"


def normalize_documento(values: pd.Series) -> pd.Series:
    """'1.012.345.678' / ' 1012345678 ' -> '1012345678'."""
    digits = values.astype("string").str.replace(r"\D", "", regex=True)
    return digits.mask(digits == "")


def normalize_name(values: pd.Series) -> pd.Series:
    """Colapsa espacios y aplica mayúscula inicial: '  LAURA   gómez ' -> 'Laura Gómez'."""
    clean = values.astype("string").str.strip().str.replace(r"\s+", " ", regex=True)
    return clean.str.title()


def normalize_catalog(values: pd.Series, catalog: dict[str, str]) -> pd.Series:
    """Mapea variantes (mayúsculas, sin tilde, espacios) al valor canónico; si no existe, NA."""
    keys = (
        values.astype("string")
        .str.strip()
        .map(lambda v: _strip_accents(v).casefold() if isinstance(v, str) else v)
    )
    return keys.map(catalog).astype("string")


def normalize_city(values: pd.Series) -> pd.Series:
    return normalize_catalog(values, _CIUDADES_CANON)


def normalize_resultado(values: pd.Series) -> pd.Series:
    return normalize_catalog(values, _RESULTADOS_CANON)


def parse_money(values: pd.Series) -> pd.Series:
    """Acepta números o texto en formato colombiano: '$ 1.234.567,50' -> 1234567.5.

    Un texto como '150.000' (punto de miles, sin símbolo) es formato colombiano: vale 150000,
    no 150. Por eso esos textos no pasan por la conversión numérica directa.
    """
    is_text = values.map(lambda v: isinstance(v, str)).to_numpy(dtype=bool)
    matches = values.astype("string").str.fullmatch(_MILES_CO, na=False).to_numpy(dtype=bool)
    colombian = is_text & matches
    numeric = pd.to_numeric(values.mask(colombian), errors="coerce").astype("float64")
    text = values.where(numeric.isna()).astype("string")
    is_negative = text.str.contains("-", regex=False, na=False)
    cleaned = text.str.replace(r"[^\d,]", "", regex=True).str.replace(",", ".", regex=False)
    # Coma antes de punto ('1,234.50') no es formato colombiano: es ilegible, no un monto menor.
    foreign = text.str.contains(r",.*\.", regex=True, na=False)
    cleaned = cleaned.mask((cleaned == "") | foreign)
    parsed = pd.to_numeric(cleaned, errors="coerce").astype("float64")
    parsed = parsed.where(~is_negative.to_numpy(dtype=bool), -parsed)
    return numeric.fillna(parsed)


def parse_dates(values: pd.Series) -> pd.Series:
    """Fechas ISO (o celdas de Excel) y dd/mm/aaaa en la misma columna."""
    text = values.astype("string").str.strip()
    iso = pd.to_datetime(text.str.slice(0, 10), format="%Y-%m-%d", errors="coerce")
    dmy = pd.to_datetime(text, format="%d/%m/%Y", errors="coerce")
    return iso.fillna(dmy)


def parse_datetimes(values: pd.Series) -> pd.Series:
    """Fecha y hora ISO en hora de Colombia (UTC-5 todo el año).

    Un valor con zona ('…Z', '…-05:00') se convierte; lo que no empieza por una fecha queda vacío
    para que lo rechace la regla de calidad en lugar de detener la carga.
    """
    text = values.astype("string").str.strip()
    text = text.where(text.str.match(r"\d{4}-\d{2}-\d{2}", na=False))
    zoned = text.str.contains(r"T?\d{2}:\d{2}.*(?:Z|[+-]\d{2}:?\d{2})$", regex=True, na=False)
    local = pd.to_datetime(text.mask(zoned), format="ISO8601", errors="coerce")
    utc = pd.to_datetime(text.where(zoned), format="ISO8601", errors="coerce", utc=True)
    return local.fillna(utc.dt.tz_localize(None) - pd.Timedelta(hours=5))


def aging_bucket(dias_mora: pd.Series) -> pd.Series:
    """Franja de mora como categoría ordenada (0 = 'Al día', 1-30, …, >180)."""
    return pd.cut(dias_mora, bins=BUCKET_EDGES, labels=BUCKETS, ordered=True)


def _int(values: pd.Series) -> pd.Series:
    return pd.to_numeric(values, errors="coerce").astype("Int64")


# ---------------------------------------------------------------------- por dataset
def clean_clientes(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["id_cliente"] = out["id_cliente"].astype("string").str.strip()
    out["documento"] = normalize_documento(out["documento"])
    out["nombre"] = normalize_name(out["nombre"])
    out["ciudad"] = normalize_city(out["ciudad"])
    out["segmento"] = out["segmento"].astype("string").str.strip()
    out["fecha_vinculacion"] = parse_dates(out["fecha_vinculacion"])
    return out


def clean_obligaciones(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    for col in ("id_obligacion", "id_cliente", "producto"):
        out[col] = out[col].astype("string").str.strip()
    out["monto_desembolsado"] = parse_money(out["monto_desembolsado"])
    out["plazo_meses"] = _int(out["plazo_meses"])
    out["tasa_mensual"] = pd.to_numeric(out["tasa_mensual"], errors="coerce")
    out["fecha_desembolso"] = parse_dates(out["fecha_desembolso"])
    return out


def clean_gestores(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["id_gestor"] = out["id_gestor"].astype("string").str.strip()
    out["nombre"] = normalize_name(out["nombre"])
    out["equipo"] = out["equipo"].astype("string").str.strip()
    return out


def clean_cortes(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["id_obligacion"] = out["id_obligacion"].astype("string").str.strip()
    out["fecha_corte"] = parse_dates(out["fecha_corte"])
    out["saldo_capital"] = parse_money(out["saldo_capital"])
    out["dias_mora"] = _int(out["dias_mora"])
    return out


def clean_pagos(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["id_pago"] = out["id_pago"].astype("string").str.strip()
    out["id_obligacion"] = out["id_obligacion"].astype("string").str.strip()
    out["fecha_pago"] = parse_dates(out["fecha_pago"])
    out["valor"] = parse_money(out["valor"])
    out["canal"] = out["canal"].astype("string").str.strip()
    return out


def clean_gestiones(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    for col in ("id_gestion", "id_obligacion", "id_gestor", "canal"):
        out[col] = out[col].astype("string").str.strip()
    out["resultado_original"] = out["resultado"]
    out["resultado"] = normalize_resultado(out["resultado"])
    out["fecha_gestion"] = parse_datetimes(out["fecha_gestion"])
    out["fecha_promesa"] = parse_dates(out["fecha_promesa"])
    out["valor_promesa"] = parse_money(out["valor_promesa"])
    return out


def clean_all(raw: RawData) -> RawData:
    return RawData(
        clientes=clean_clientes(raw.clientes),
        obligaciones=clean_obligaciones(raw.obligaciones),
        gestores=clean_gestores(raw.gestores),
        cortes=clean_cortes(raw.cortes),
        pagos=clean_pagos(raw.pagos),
        gestiones=clean_gestiones(raw.gestiones),
    )


SCOPED_DATES: dict[str, str] = {
    "obligaciones": "fecha_desembolso",
    "cortes": "fecha_corte",
    "pagos": "fecha_pago",
    "gestiones": "fecha_gestion",
}


def scope_to_cut(data: RawData, as_of: date) -> tuple[RawData, dict[str, int]]:
    """Recorta los exportes a lo que se conocía en la fecha de corte ``as_of``.

    Sirve para reprocesar un mes pasado con exportes más recientes. Un registro fechado entre
    ``as_of`` y el último corte del exporte no es un error, sino un hecho que todavía no había
    ocurrido; por eso queda *fuera de alcance* y no va a cuarentena. Lo que tenga fecha posterior
    al último corte del exporte sí es una fecha futura: se conserva para que lo rechacen las
    reglas de calidad. Las fechas vacías también se conservan por la misma razón.

    Devuelve los datos recortados y cuántas filas quedaron fuera de alcance por dataset.
    """
    data_cut = data.cortes["fecha_corte"].max()
    limit = pd.Timestamp(as_of)
    if pd.isna(data_cut) or limit >= data_cut:
        return data, {}

    frames: dict[str, pd.DataFrame] = {f.name: getattr(data, f.name) for f in fields(data)}
    excluded: dict[str, int] = {}
    for name, column in SCOPED_DATES.items():
        frame = frames[name]
        day = frame[column].dt.normalize()
        later = (day > limit) & (day <= data_cut)
        if later.any():
            excluded[name] = int(later.sum())
            frames[name] = frame[~later].reset_index(drop=True)
    return RawData(**frames), excluded


def month_label(dates: pd.Series) -> pd.Series:
    """'2026-10' para agrupar por mes calendario."""
    return dates.dt.strftime("%Y-%m")


def safe_ratio(num: pd.Series, den: pd.Series) -> pd.Series:
    return (num / den.replace(0, np.nan)).astype("float64")
