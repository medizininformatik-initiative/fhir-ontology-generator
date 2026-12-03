"""Helpers shared by the generator test modules"""

import json
from pathlib import Path

import pytest
from dataportal_generator.common.model.fhir.nav_structure_definition import (
    NavStructureDefinition,
    ensure_struct_def_is_navigable,
)
from fhir.resources.R4B.structuredefinition import StructureDefinition
from fhir.resources.R4B.valueset import ValueSet


class MockPackageManager:
    """Package manager stand-in serving the structure definitions and value sets in a directory"""

    def __init__(self, directory: Path):
        self.__struct_defs: dict[str, NavStructureDefinition] = {}
        self.__value_sets: list[ValueSet] = []
        for path in sorted(directory.glob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            match data["resourceType"]:
                case "StructureDefinition":
                    struct_def = ensure_struct_def_is_navigable(StructureDefinition.model_validate(data))
                    self.__struct_defs[struct_def.url] = struct_def
                case "ValueSet":
                    self.__value_sets.append(ValueSet.model_validate(data))

    def find_struct_def(self, url: str) -> NavStructureDefinition | None:
        return self.__struct_defs.get(url)

    def find_value_set(self, canonical: str) -> ValueSet | None:
        url, _, version = canonical.partition("|")
        return next(
            (vs for vs in self.__value_sets if vs.url == url and (not version or vs.version == version)),
            None,
        )


def cases(part_dir: Path, input_file_name: str) -> list:
    """
    Collects the test cases below the provided directory. Each directory containing a file with the provided name is a
    test case. Test IDs are the case directory paths relative to the part directory. Cases documenting known bugs carry
    an ``"xfail": "<reason>"`` entry in their ``expected.json`` file and are marked as strict expected failures
    """
    params = []
    for path in sorted(part_dir.rglob(input_file_name)):
        case_dir = path.parent
        expected = json.loads((case_dir / "expected.json").read_text(encoding="utf-8"))
        marks = [pytest.mark.xfail(reason=expected["xfail"], strict=True)] if "xfail" in expected else []
        case_id = str(case_dir.relative_to(part_dir))
        params.append(pytest.param(case_dir, id=case_id, marks=marks))
    return params
