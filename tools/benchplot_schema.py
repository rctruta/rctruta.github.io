"""Frozen Pydantic V2 contracts for BenchPlotCube and BenchPlotCatalog.

Mirrors schemas/cube.schema.json and schemas/catalog.schema.json.
"""

from __future__ import annotations

from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator


class CubeMeta(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    cube_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{4,64}$")
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{1,63}$")
    study_id: Optional[str] = Field(default=None, min_length=1)
    dataset: Optional[str] = Field(default=None, min_length=1)
    host: Optional[str] = Field(default=None, min_length=1)
    seal_sha256: Optional[str] = Field(default=None, pattern=r"^[a-fA-F0-9]{16,64}$")
    source_uri: Optional[str] = Field(default=None, min_length=1)
    created_at: Optional[str] = Field(default=None, min_length=1)
    tags: List[str] = Field(default_factory=list)


class DimensionSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str = Field(min_length=1)
    label: str = Field(min_length=1)
    ordered: bool = False
    values: List[str] = Field(min_length=1)
    labels: Dict[str, str] = Field(default_factory=dict)
    default: Optional[str] = None

    @model_validator(mode="after")
    def _validate_default(self) -> DimensionSpec:
        if self.default is not None and self.default not in self.values:
            raise ValueError(f"Dimension {self.key!r} default {self.default!r} not in values {self.values!r}")
        return self


class SeriesSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    color: Optional[str] = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    constant_over: List[str] = Field(default_factory=list)
    constant_note: Optional[str] = None


class MetricSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str = Field(min_length=1)
    label: str = Field(min_length=1)
    unit: str = ""
    direction: Literal["lower_is_better", "higher_is_better", "neutral"] = "lower_is_better"
    decimals: int = Field(default=3, ge=0, le=6)
    default: bool = False


class MetricPoint(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    value: float
    min: Optional[float] = None
    max: Optional[float] = None
    n: Optional[int] = Field(default=None, ge=1)


class CubeRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    dims: Dict[str, str]
    series: str = Field(min_length=1)
    values: Dict[str, MetricPoint] = Field(min_length=1)


class ContextNote(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    label: Optional[str] = None
    note: Optional[str] = None
    code: Optional[str] = None


class BenchPlotCube(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["1.0"] = "1.0"
    meta: Optional[CubeMeta] = None
    title: str = Field(min_length=1)
    subtitle: Optional[str] = None
    default_x: Optional[str] = None
    default_chart: Literal["auto", "line", "bar"] = "auto"
    dimensions: List[DimensionSpec] = Field(min_length=1)
    series: List[SeriesSpec] = Field(min_length=1)
    metrics: List[MetricSpec] = Field(min_length=1)
    records: List[CubeRecord] = Field(min_length=1)
    context_notes: Dict[str, ContextNote] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_references(self) -> BenchPlotCube:
        dim_keys = {d.key for d in self.dimensions}
        series_ids = {s.id for s in self.series}
        metric_keys = {m.key for m in self.metrics}

        if self.default_x is not None and self.default_x not in dim_keys:
            raise ValueError(f"default_x {self.default_x!r} not in dimensions {sorted(dim_keys)}")

        for s in self.series:
            for ck in s.constant_over:
                if ck not in dim_keys:
                    raise ValueError(f"Series {s.id!r} constant_over {ck!r} not in dimensions")

        for idx, rec in enumerate(self.records):
            if rec.series not in series_ids:
                raise ValueError(f"Record #{idx} references unknown series {rec.series!r}")
            for dk in rec.dims:
                if dk not in dim_keys:
                    raise ValueError(f"Record #{idx} references unknown dimension {dk!r}")
            for mk in rec.values:
                if mk not in metric_keys:
                    raise ValueError(f"Record #{idx} references unknown metric {mk!r}")
        return self


class CatalogEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    cube_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{4,64}$")
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{1,63}$")
    title: str = Field(min_length=1)
    study_id: Optional[str] = None
    dataset: Optional[str] = None
    host: Optional[str] = None
    seal_sha256: Optional[str] = Field(default=None, pattern=r"^[a-fA-F0-9]{16,64}$")
    source_uri: Optional[str] = None
    cube_path: str = Field(min_length=1)
    dimensions: List[str] = Field(min_length=1)
    series: List[str] = Field(min_length=1)
    metrics: List[str] = Field(min_length=1)
    record_count: int = Field(ge=1)
    tags: List[str] = Field(default_factory=list)


class BenchPlotCatalog(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["1.0"] = "1.0"
    generated_at: Optional[str] = None
    cubes: List[CatalogEntry] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_unique_ids(self) -> BenchPlotCatalog:
        seen: set[str] = set()
        for entry in self.cubes:
            if entry.cube_id in seen:
                raise ValueError(f"Duplicate cube_id in catalog: {entry.cube_id!r}")
            seen.add(entry.cube_id)
        return self
