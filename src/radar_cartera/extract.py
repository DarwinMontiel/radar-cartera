"""Extracción: lee los exportes de los sistemas de origen sin interpretar tipos todavía.

Todo se lee como texto (o el tipo nativo de Excel) para que la limpieza sea explícita y
auditable: nada de inferencias silenciosas que conviertan un documento ``0012345`` en ``12345``.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from pathlib import Path

import pandas as pd


@dataclass
class RawData:
    clientes: pd.DataFrame
    obligaciones: pd.DataFrame
    gestores: pd.DataFrame
    cortes: pd.DataFrame
    pagos: pd.DataFrame
    gestiones: pd.DataFrame

    def row_counts(self) -> dict[str, int]:
        return {f.name: len(getattr(self, f.name)) for f in fields(self)}


class SourceError(FileNotFoundError):
    """Falta un archivo de origen obligatorio, o le faltan columnas."""


#: Columnas obligatorias por archivo (el nombre sin extensión; ``corte`` para los mensuales).
COLUMNS: dict[str, tuple[str, ...]] = {
    "clientes": (
        "id_cliente", "documento", "nombre", "ciudad", "segmento", "fecha_vinculacion",
    ),
    "obligaciones": (
        "id_obligacion", "id_cliente", "producto", "monto_desembolsado", "plazo_meses",
        "tasa_mensual", "fecha_desembolso",
    ),
    "gestores": ("id_gestor", "nombre", "equipo"),
    "corte": ("id_obligacion", "fecha_corte", "saldo_capital", "dias_mora"),
    "pagos": ("id_pago", "id_obligacion", "fecha_pago", "valor", "canal"),
    "gestiones": (
        "id_gestion", "id_obligacion", "id_gestor", "fecha_gestion", "canal", "resultado",
        "fecha_promesa", "valor_promesa",
    ),
}  # fmt: skip


def _csv(path: Path) -> pd.DataFrame:
    if not path.exists():
        raise SourceError(f"No se encontró el archivo de origen: {path}")
    # utf-8-sig: un CSV guardado desde Excel trae BOM y cambiaría el nombre de la primera columna.
    frame = pd.read_csv(
        path, dtype=str, keep_default_na=False, na_values=[""], encoding="utf-8-sig"
    )
    return _require(frame, COLUMNS[path.stem.split("_")[0]], path)


def _require(frame: pd.DataFrame, columns: tuple[str, ...], path: Path) -> pd.DataFrame:
    missing = [c for c in columns if c not in frame.columns]
    if missing:
        raise SourceError(f"A {path.name} le faltan columnas: {', '.join(missing)}")
    return frame


def read_raw(raw_dir: Path) -> RawData:
    cut_files = sorted((raw_dir / "cartera").glob("corte_*.csv"))
    if not cut_files:
        raise SourceError(f"No hay cortes de cartera en {raw_dir / 'cartera'}")
    cortes = pd.concat([_csv(p).assign(archivo=p.name) for p in cut_files], ignore_index=True)

    pagos_path = raw_dir / "pagos.xlsx"
    if not pagos_path.exists():
        raise SourceError(f"No se encontró el archivo de origen: {pagos_path}")
    pagos = pd.read_excel(
        pagos_path, sheet_name="Recaudo", dtype={"id_pago": str, "id_obligacion": str}
    )
    _require(pagos, COLUMNS["pagos"], pagos_path)

    return RawData(
        clientes=_csv(raw_dir / "clientes.csv"),
        obligaciones=_csv(raw_dir / "obligaciones.csv"),
        gestores=_csv(raw_dir / "gestores.csv"),
        cortes=cortes,
        pagos=pagos,
        gestiones=_csv(raw_dir / "gestiones.csv"),
    )
