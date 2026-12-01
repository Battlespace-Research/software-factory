"""Finding the project a folder belongs to: where its records live and where its product is."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from swfactory.config import PROJECT_CONFIG, RECORDS_FOLDER, _read_yaml


@dataclass(frozen=True)
class ProjectPaths:
    """``records`` holds ``sw-factory.yaml``; ``root`` is the product (the same folder in the ``in-repo`` layout)."""

    records: Path
    root: Path
    layout: str


def find_project(start: Path) -> ProjectPaths:
    """Walk up from ``start``; in each folder take ``sw-factory.yaml``, else ``.sw-factory/sw-factory.yaml``.

    Only ``layout`` and ``product_root`` are read (no validation). Raises ``FileNotFoundError`` naming ``start``
    when there is no project, and ``ConfigError`` when the file cannot be read or parsed.
    """
    here = Path(start).resolve()
    for folder in (here, *here.parents):
        for records in (folder, folder / RECORDS_FOLDER):
            config = records / PROJECT_CONFIG
            if config.is_file():
                data = _read_yaml(config)
                if not isinstance(data, dict):
                    data = {}
                layout = data.get("layout", "in-repo")
                if layout == "beside":
                    root = (records / str(data.get("product_root", ".."))).resolve()
                else:
                    root = records
                return ProjectPaths(records=records, root=root, layout=str(layout))
    raise FileNotFoundError(f"no {PROJECT_CONFIG} in {start} or any folder above it")
