import json
import re
import shutil
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from dataportal_generator.common.model.project import InputDir, OutputDir

from dataportal_generator.cohort_selection.generators.cql_mapping import (
    CQLMappingGenerationError,
    generate_cql_mapping,
)

from .shared import MockPackageManager, cases

_CQL_MAPPING_RESOURCES = Path(__file__).parent / "resources" / "cql_mapping"


def _project(case_dir: Path, project_dir: Path) -> MagicMock:
    """
    Project stand-in whose input directory contains the modules of the test case and whose package manager serves the
    structure definitions shared by all test cases
    """
    modules_dir = project_dir / "input" / "cohort_selection" / "modules"
    if (case_dir / "modules").exists():
        shutil.copytree(case_dir / "modules", modules_dir)
    else:
        modules_dir.mkdir(parents=True)
    # Required by the generator although its content is not used
    mapping_file = project_dir / "output" / "cohort_selection" / "concept_trees" / "criterion_mapping.json"
    mapping_file.parent.mkdir(parents=True)
    mapping_file.write_text("{}", encoding="utf-8")

    project = MagicMock(name="project")
    # Criterion mapping loading is cached by project name
    project.name = str(project_dir)
    project.input = InputDir(project_dir / "input")
    project.output = OutputDir(project_dir / "output")
    project.package_manager = MockPackageManager(_CQL_MAPPING_RESOURCES / "package")
    return project


def _normalized(entry: dict, keep_resource_type: bool = False) -> dict:
    """Normalizes a CQL mapping entry such that the order of set-like lists is irrelevant"""
    entry = json.loads(json.dumps(entry))
    if not keep_resource_type:
        entry.pop("resourceType", None)
    for param in [entry.get(k) for k in ("termCode", "value", "timeRestriction")] + entry.get("attributes", []):
        if param:
            param["types"] = sorted(param["types"])
    return entry


def _run(case_dir: Path, project_dir: Path) -> list[dict]:
    project = _project(case_dir, project_dir)
    input_file = case_dir / "input.json"
    modules = json.loads(input_file.read_text(encoding="utf-8"))["modules"] if input_file.exists() else None
    generate_cql_mapping(project, modules)
    output_file = project_dir / "output" / "cohort_selection" / "mappings" / "cql_mapping.json"
    return json.loads(output_file.read_text(encoding="utf-8"))


@pytest.mark.parametrize("case_dir", cases(_CQL_MAPPING_RESOURCES, "expected.json"))
def test_generate_cql_mapping(case_dir: Path, tmp_path: Path):
    """
    Case directories are organized by the part of the criterion definitions they target (``identifier``, ``value``,
    ``time_restriction``, ``attributes``). Cases in ``project`` cover the discovery of modules and criterion definitions
    while cases in ``criterion`` cover criterion definitions with all parts present. All cases share the structure
    definitions in ``cql_mapping/package/``. Each case directory contains:

    - ``modules/``: (Optional) Content of the project's modules directory (``input/cohort_selection/modules``)
    - ``input.json``: (Optional) ``{"modules": [...]}`` listing the modules passed to the function
    - ``expected.json``: ``{"result": [...]}`` listing the expected CQL mapping entries in the output file (in any
      order) or ``{"error": {"type": "...", "message": "..."}}`` listing the type and a substring of the message of the
      error causing the generation to fail

    The ``resourceType`` field of the mapping entries is checked by ``test_generate_cql_mapping_sets_resource_type``
    """
    expected = json.loads((case_dir / "expected.json").read_text(encoding="utf-8"))

    if error := expected.get("error"):
        with pytest.raises(CQLMappingGenerationError) as exc_info:
            _run(case_dir, tmp_path)
        cause = exc_info.value.__cause__
        assert type(cause).__name__ == error["type"]
        assert re.search(re.escape(error["message"]), str(cause))
        return

    result = _run(case_dir, tmp_path)

    assert len(result) == len(expected["result"])
    assert {e["name"]: _normalized(e) for e in result} == {e["name"]: _normalized(e) for e in expected["result"]}


@pytest.mark.xfail(reason="generate_cql_mapping does not set the 'resourceType' field of mapping entries", strict=True)
def test_generate_cql_mapping_sets_resource_type(tmp_path: Path):
    case_dir = _CQL_MAPPING_RESOURCES / "criterion" / "all-parts"
    expected = json.loads((case_dir / "expected.json").read_text(encoding="utf-8"))

    result = _run(case_dir, tmp_path)

    assert [_normalized(e, keep_resource_type=True) for e in result] == [
        _normalized(e, keep_resource_type=True) for e in expected["result"]
    ]
