import json
import logging
import re
from collections.abc import Iterable
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from dataportal_generator.common.config.project import ProjectConfig
from dataportal_generator.common.model.project import Project
from dataportal_generator.common.terminology import TerminologySource
from fhir.resources.R4B.coding import Coding
from fhir.resources.R4B.conceptmap import ConceptMap
from fhir.resources.R4B.elementdefinition import ElementDefinitionBinding

from dataportal_generator.cohort_selection.generators.concept_tree import (
    ConceptTreeGenerationError,
    CriterionConceptTreeGenerator,
    _cmp_binding_strength,
    _merge_codings,
)
from dataportal_generator.cohort_selection.model.concept_tree import ConceptTreeGroup
from dataportal_generator.cohort_selection.model.criterion import CriterionDefinition

from .shared import MockPackageManager, cases

_CONCEPT_TREE_RESOURCES = Path(__file__).parent / "resources" / "concept_tree"
_IMPLICIT_DEFINITION_CASES = _CONCEPT_TREE_RESOURCES / "implicit_definition"
_GENERATE_CASES = _CONCEPT_TREE_RESOURCES / "generate"
_HIERARCHY_CASES = _CONCEPT_TREE_RESOURCES / "hierarchy"

_EXPECTED_ERRORS = {
    "ConceptTreeGenerationError": ConceptTreeGenerationError,
    "ValueError": ValueError,
}


@pytest.mark.parametrize(
    argnames=["a", "b", "expected"],
    argvalues=[
        pytest.param(
            Coding(system="A", code="a"),
            Coding(system=None, code=None),
            Coding(system="A", code="a"),
            id="mergeable-coding-right-empty",
        ),
        pytest.param(
            Coding(system="A", code=None),
            Coding(system=None, code="a"),
            Coding(system="A", code="a"),
            id="mergeable-coding-left-system-right-code",
        ),
        pytest.param(
            Coding(system="A", code=None),
            Coding(system="A", code="a"),
            Coding(system="A", code="a"),
            id="mergeable-coding-same-value-in-single-field",
        ),
        pytest.param(
            Coding(system="A", code="a"),
            Coding(system="A", code="a"),
            Coding(system="A", code="a"),
            id="mergeable-coding-same-value-in-multiple-fields",
        ),
        pytest.param(
            Coding(system="A", code="a"),
            Coding(system="B", code="a"),
            None,  # Conflict
            id="conflict-single-field",
        ),
        pytest.param(
            Coding(system="A", code="a"),
            Coding(system="B", code="b", display="b"),
            None,  # Conflict
            id="conflict-multiple-fields",
        ),
    ],
)
def test__merge_codings(a: Coding, b: Coding, expected):
    try:
        assert _merge_codings(a, b) == expected
    except ValueError:
        assert expected is None


@pytest.mark.parametrize(
    argnames=["a", "b", "expected"],
    argvalues=[
        pytest.param(
            ElementDefinitionBinding(strength="required"),
            ElementDefinitionBinding(strength="example"),
            3,
            id="simple",
        ),
        pytest.param(
            ElementDefinitionBinding(strength="example"),
            None,
            1,
            id="none-weaker-than-weakest-binding-strength",
        ),
    ],
)
def test__cmp_binding_strength(a, b, expected):
    assert _cmp_binding_strength(a, b) == expected


### CriterionConceptTreeGenerator tests ################################################################################


def _normalized(group: dict) -> dict:
    """
    Normalizes serialized concept tree group such that the order of concept tree entries and their parents and children
    is irrelevant
    """
    data = json.loads(ConceptTreeGroup.model_validate(group).model_dump_json(exclude_none=True))
    for tree in data.get("trees", {}).values():
        entries = [
            e if isinstance(e, str) else {k: sorted(v) if isinstance(v, list) else v for k, v in e.items()}
            for e in tree["entries"]
        ]
        tree["entries"] = sorted(entries, key=lambda e: e if isinstance(e, str) else e["code"])
    return data


def _written_tree_groups(tree_dir: Path) -> dict[str, dict]:
    groups = {}
    for path in tree_dir.glob("*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        assert path.stem == ConceptTreeGroup.uuid_of(data["identifier"]), "File name has to match identifier UUID"
        groups[data["identifier"]] = _normalized(data)
    return groups


@pytest.fixture(scope="module")
def terminology_src(terminology_server: str) -> TerminologySource:
    config = ProjectConfig.model_validate({"terminology_source": {"base_url": terminology_server}})
    return TerminologySource(SimpleNamespace(config=config))


class TestCriterionConceptTreeGenerator:
    """
    Inputs (structure definitions, criterion definitions, etc.) and expected outputs of the test cases are loaded from
    ``resources/concept_tree/<method>/<test case>/``. Structure definitions are served by a package manager stand-in
    while the terminology resources in ``resources/terminologies.json`` are served by an actual terminology server
    (see ``conftest.py``). The expected outputs consist either of the expected return value and the concept tree groups
    written to disk or the expected error type and a substring of its message (``expected.json``)

    The tests for ``_generate_for_implicit_definition`` cover all supported data types of the targeted element and the
    kinds of restrictions on them (bindings, fixed values, patterns, slicing, ...). The tests for ``generate`` thus only
    cover the handling of the individual parts of a criterion definition (identifier, value, attributes)
    """

    @pytest.fixture(scope="function")
    def cct_gen(self, project: Project, terminology_server) -> CriterionConceptTreeGenerator:
        return CriterionConceptTreeGenerator(project)

    @pytest.fixture(autouse=True)
    def _clear_cs_version_cache(self):
        # The default code system version cache is shared across all generator instances
        cache = CriterionConceptTreeGenerator._CriterionConceptTreeGenerator__CS_DEFAULT_VERSION_CACHE
        cache.clear()
        yield
        cache.clear()

    @pytest.fixture
    def tree_dir(self, tmp_path: Path) -> Path:
        path = tmp_path / "concept_trees" / "trees"
        path.mkdir(parents=True)
        return path

    @staticmethod
    def _project(package_dir: Path, terminology_src: TerminologySource, tree_dir: Path) -> MagicMock:
        project = MagicMock(name="project")
        project.package_manager = MockPackageManager(package_dir)
        project.terminology_src = terminology_src
        project.output.cohort_selection.mkdirs.return_value = tree_dir
        return project

    @pytest.mark.parametrize(
        argnames=["vs_canonical", "expected"],
        argvalues=[
            pytest.param(
                "http://example.org/fhir/ValueSet/example-composed|1.0.0",
                {"http://snomed.info/sct", "http://hl7.org/fhir/sid/icd-10-cm"},
                id="value-set-composed",
            ),
            pytest.param(
                "http://example.org/fhir/ValueSet/example-composed-vs|1.0.0",
                {"http://snomed.info/sct", "http://hl7.org/fhir/sid/icd-10-cm"},
                id="value-set-composed-of-other-vs",
            ),
            pytest.param(
                "http://example.org/fhir/ValueSet/example-composed|1.0.0",
                {"http://snomed.info/sct", "http://hl7.org/fhir/sid/icd-10-cm"},
                id="value-set-expansion",
            ),
        ],
    )
    def test__get_composing_code_system_canonicals(self, vs_canonical: str, expected, cct_gen):
        """
        This test exists since it tests handling of different types of returns of the terminology data source we have
        no influence over
        """
        assert cct_gen._get_composing_code_system_canonicals(vs_canonical) == expected

    @staticmethod
    def _check(call, expected: dict, tree_dir: Path, caplog: pytest.LogCaptureFixture):
        if error := expected.get("error"):
            with pytest.raises(_EXPECTED_ERRORS[error["type"]], match=re.escape(error["message"])):
                call()
            return
        with caplog.at_level(logging.WARNING):
            result = call()
        assert result == expected["result"]
        assert _written_tree_groups(tree_dir) == {g["identifier"]: _normalized(g) for g in expected["trees"]}
        if warning := expected.get("warning"):
            assert warning in caplog.text
        else:
            assert not caplog.records, "Unexpected warnings"

    @pytest.mark.parametrize("case_dir", cases(_IMPLICIT_DEFINITION_CASES, "input.json"))
    def test_generation_from_implicit_definition(self, case_dir: Path, terminology_src, tree_dir, caplog):
        """
        Case directories are organized by the data type of the targeted element (``code``, ``coding``,
        ``codeable_concept``) and the kind of restriction placed on it. Cases in ``element`` cover the target element
        itself independent of restrictions. Each case directory contains:

        - ``package/``: Structure definitions served by the package manager
        - ``input.json``: URL of the structure definition serving as the context, the identifier, and the FHIRPath
          expression pointing to the target element passed to the method
        - ``expected.json``: ``{"result": [...], "trees": [...], "warning": "..."}`` (``warning`` is optional) or
          ``{"error": {"type": "...", "message": "..."}}``
        """
        project = self._project(case_dir / "package", terminology_src, tree_dir)
        inputs = json.loads((case_dir / "input.json").read_text(encoding="utf-8"))
        expected = json.loads((case_dir / "expected.json").read_text(encoding="utf-8"))
        generator = CriterionConceptTreeGenerator(project)
        # Set by ``generate`` normally
        generator._CriterionConceptTreeGenerator__struct_def = project.package_manager.find_struct_def(
            inputs["structureDefinition"]
        )

        self._check(
            lambda: generator._generate_for_implicit_definition(inputs["identifier"], inputs["expression"]),
            expected,
            tree_dir,
            caplog,
        )

    @pytest.mark.parametrize("case_dir", cases(_HIERARCHY_CASES, "input.json"))
    def test_generation_from_implicit_definition_with_hierarchical_code_system(
        self, case_dir: Path, terminology_src, tree_dir, caplog
    ):
        """
        Handling of code systems defining a hierarchy (``CodeSystem.hierarchyMeaning``). Since the terminology server
        used in the tests does not support the ``$closure`` operation, ``TerminologySource.closure`` is replaced by a
        stand-in returning the closure table of the test case. Each case directory contains:

        - ``package/``: Structure definitions served by the package manager
        - ``input.json``: Same as for ``test_generation_from_implicit_definition``
        - ``closure.json``: (Optional) ``ConceptMap`` resource returned by the ``$closure`` operation. If absent, a
          ``ConceptMap`` resource without any groups (i.e. no hierarchy found) is returned
        - ``expected.json``: Same as for ``test_generation_from_implicit_definition`` with the additional entry
          ``closureRequests`` listing the codings passed to each ``$closure`` operation invocation
        """
        project = self._project(case_dir / "package", terminology_src, tree_dir)
        inputs = json.loads((case_dir / "input.json").read_text(encoding="utf-8"))
        expected = json.loads((case_dir / "expected.json").read_text(encoding="utf-8"))
        closure_path = case_dir / "closure.json"
        closure_map = (
            ConceptMap.model_validate_json(closure_path.read_text(encoding="utf-8"))
            if closure_path.exists()
            else ConceptMap(status="active")
        )
        closure_requests = []

        def closure(concepts: Iterable[Coding], *_, **__) -> ConceptMap:
            closure_requests.append([{"system": c.system, "version": c.version, "code": c.code} for c in concepts])
            return closure_map

        generator = CriterionConceptTreeGenerator(project)
        # Set by ``generate`` normally
        generator._CriterionConceptTreeGenerator__struct_def = project.package_manager.find_struct_def(
            inputs["structureDefinition"]
        )

        with patch.object(terminology_src, "closure", side_effect=closure):
            self._check(
                lambda: generator._generate_for_implicit_definition(inputs["identifier"], inputs["expression"]),
                expected,
                tree_dir,
                caplog,
            )

        key = lambda c: (c["system"], c["code"])
        assert [sorted(r, key=key) for r in closure_requests] == [
            sorted(r, key=key) for r in expected["closureRequests"]
        ]

    def test_reuse_of_existing_value_set_tree_groups(
        self, terminology_src, tree_dir
    ):
        case_dir = _IMPLICIT_DEFINITION_CASES / "codeable_concept" / "pattern-codeable-concept-with-binding"
        project = self._project(case_dir / "package", terminology_src, tree_dir)
        inputs = json.loads((case_dir / "input.json").read_text(encoding="utf-8"))
        vs_canonical = "http://example.org/fhir/ValueSet/vs-b|1.0.0"
        existing = tree_dir / (ConceptTreeGroup.uuid_of(vs_canonical) + ".json")
        existing.write_text(json.dumps({"identifier": vs_canonical}), encoding="utf-8")
        # Existing tree groups are determined during initialization
        generator = CriterionConceptTreeGenerator(project)
        generator._CriterionConceptTreeGenerator__struct_def = project.package_manager.find_struct_def(
            inputs["structureDefinition"]
        )

        result = generator._generate_for_implicit_definition(inputs["identifier"], inputs["expression"])

        assert result == [vs_canonical, inputs["identifier"]]
        assert json.loads(existing.read_text(encoding="utf-8")) == {"identifier": vs_canonical}, (
            "Existing value set tree group should not be regenerated"
        )
        assert (tree_dir / (ConceptTreeGroup.uuid_of(inputs["identifier"]) + ".json")).exists()

    @pytest.mark.parametrize("case_dir", cases(_GENERATE_CASES, "criterion.json"))
    def test_generate(self, case_dir: Path, terminology_src, tree_dir, caplog):
        """
        Case directories are organized by the part of the criterion definition they target (``identifier``, ``value``,
        ``attributes``). Cases in ``criterion`` cover criterion-level behavior. All cases share the structure
        definitions in ``generate/package/``. Each case directory contains:

        - ``criterion.json``: Criterion definition to generate concept trees for
        - ``expected.json``: ``{"result": {...}, "trees": [...]}`` listing the expected mapping and concept tree
          groups written to disk or ``{"error": {"type": "...", "message": "..."}}``
        """
        project = self._project(_GENERATE_CASES / "package", terminology_src, tree_dir)
        crit_def = CriterionDefinition.model_validate_json((case_dir / "criterion.json").read_text(encoding="utf-8"))
        expected = json.loads((case_dir / "expected.json").read_text(encoding="utf-8"))

        self._check(
            lambda: CriterionConceptTreeGenerator(project).generate(crit_def),
            expected,
            tree_dir,
            caplog,
        )
