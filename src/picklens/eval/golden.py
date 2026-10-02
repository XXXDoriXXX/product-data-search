import re
from pathlib import Path

import yaml
from pydantic import BaseModel, Field


class GoldenSpec(BaseModel):
    label: str
    value: str
    value_num: float | None = None
    unit: str | None = None


class HardNegative(BaseModel):
    model: str
    evidence_url: str
    evidence_title: str
    verified_exists: bool


class LabeledPage(BaseModel):
    url: str
    label_model: str
    label_source: str = "url_slug"


class GoldenModel(BaseModel):
    brand: str
    model: str
    needs_review: bool = True
    manufacturer_url: str | None = None
    ean: str | None = None
    specs: dict[str, GoldenSpec] = Field(default_factory=dict)
    hard_negatives: list[HardNegative] = Field(default_factory=list)
    labeled_pages: list[LabeledPage] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


def read_seed_models(path: Path) -> list[tuple[str, str]]:
    seeds = []
    for line in path.read_text("utf-8").splitlines():
        line = line.strip()
        if line and "|" in line:
            brand, model = line.split("|", 1)
            seeds.append((brand.strip(), model.strip()))
    return seeds


def golden_file_name(model: str) -> str:
    return re.sub(r"[^0-9A-Za-z]+", "_", model).strip("_") + ".yaml"


def load_golden(directory: Path) -> list[GoldenModel]:
    return [
        GoldenModel.model_validate(yaml.safe_load(path.read_text("utf-8")))
        for path in sorted(directory.glob("*.yaml"))
    ]


def save_golden(directory: Path, golden: GoldenModel) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / golden_file_name(golden.model)
    path.write_text(
        yaml.safe_dump(golden.model_dump(mode="json"), allow_unicode=True, sort_keys=False, width=120),
        "utf-8",
    )
    return path
