from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace

import pytest
from fhir.resources.R4B.parameters import Parameters

from dataportal_generator.common.designation import (
    DEFAULT_DISPLAY_KEY,
    DesignationResolver,
    extract_designations,
)
from dataportal_generator.common.error.translation import (
    UnresolvableCodeSystemVersionError,
)
from dataportal_generator.common.model.fhir.parameters import KeyedParameters
from dataportal_generator.common.terminology import LookupResult

SYSTEM = "http://example.org/fhir/CodeSystem/cs"


def _designation(language: str, value: str, use: str | None = None) -> dict:
    part = [{"name": "language", "valueCode": language}, {"name": "value", "valueString": value}]
    if use:
        part.append({"name": "use", "valueCoding": {"system": "http://snomed.info/sct", "code": use}})
    return {"name": "designation", "part": part}


def _lookup_output(display: str | None, designations: Sequence[tuple[str, str]] = ()) -> KeyedParameters:
    parameter = [{"name": "name", "valueString": "cs"}]
    if display is not None:
        parameter.append({"name": "display", "valueString": display})
    parameter.extend(_designation(lang, value) for lang, value in designations)
    return KeyedParameters.model_validate({"resourceType": "Parameters", "parameter": parameter})


def _supplement(url: str, version: str | None, target: str) -> SimpleNamespace:
    return SimpleNamespace(url=url, version=version, supplements=target)


class FakeTerminologySource:
    """
    Minimal stand-in for ``TerminologySource``. ``concepts`` maps code system versions to codes and their displays,
    ``supplement_designations`` maps supplement canonicals to codes and their ``(language, value)`` designations
    """

    def __init__(self, latest_version: str | None = "1"):
        self.latest_version = latest_version
        self.concepts: dict[str, dict[str, str]] = {"1": {"a": "Alpha", "b": "Beta"}, "2": {"a": "Alpha v2"}}
        self.supplements: list[SimpleNamespace] = []
        self.supplement_designations: dict[str, dict[str, list[tuple[str, str]]]] = {}
        self.transient_failures: set[str] = set()
        self.lookups: list[dict] = []
        self.code_system_calls = 0

    def code_system(self, url: str, version: str | None = None):
        self.code_system_calls += 1
        return SimpleNamespace(url=url, version=self.latest_version) if url == SYSTEM else None

    def search_supplements(self, system: str):
        return list(self.supplements)

    def batch_lookup_with_status(self, requests: Sequence[Parameters], chunk_size: int = 1_000) -> list[LookupResult]:
        results = []
        for req in requests:
            params = KeyedParameters.model_validate(req.model_dump(mode="json"))
            lookup = {
                "system": params.get_value("system"),
                "code": params.get_value("code"),
                "version": params.get_value("version"),
                "useSupplement": params.get_values("useSupplement"),
            }
            self.lookups.append(lookup)
            code = lookup["code"]
            if code in self.transient_failures:
                results.append(LookupResult("500 Internal Server Error", None))
                continue
            display = self.concepts.get(lookup["version"], {}).get(code)
            if display is None:
                results.append(LookupResult("404 Not Found", None))
                continue
            designations = [
                d for canonical in lookup["useSupplement"]
                for d in self.supplement_designations.get(canonical, {}).get(code, [])
            ]
            results.append(LookupResult("200 OK", _lookup_output(display, designations)))
        return results


@pytest.fixture
def term_src() -> FakeTerminologySource:
    src = FakeTerminologySource()
    src.supplements = [_supplement("http://example.org/supp-de", "1.0", SYSTEM)]
    src.supplement_designations = {"http://example.org/supp-de|1.0": {"a": [("de-DE", "Alfa")]}}
    return src


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "cache" / "designations.sqlite"


def _resolver(term_src, db_path) -> DesignationResolver:
    return DesignationResolver(term_src, db_path, ["de", "en"])


class TestExtractDesignations:
    def test_matches_regional_variants(self):
        params = _lookup_output("Alpha", [("de-DE", "Alfa"), ("fr", "Alphe")])
        assert extract_designations(params, ["de", "en"]) == {DEFAULT_DISPLAY_KEY: "Alpha", "de": "Alfa"}

    def test_no_fuzzy_matching(self):
        params = _lookup_output("Alpha", [("de-DE", "Alfa")])
        assert extract_designations(params, ["de"], fuzzy=False) == {DEFAULT_DISPLAY_KEY: "Alpha"}

    def test_prefers_exact_language_match(self):
        params = _lookup_output("Alpha", [("de-AT", "Alfa AT"), ("de", "Alfa"), ("de-DE", "Alfa DE")])
        assert extract_designations(params, ["de"])["de"] == "Alfa"

    def test_first_match_wins_regardless_of_use(self):
        params = KeyedParameters.model_validate(
            {
                "resourceType": "Parameters",
                "parameter": [
                    {"name": "display", "valueString": "Alpha"},
                    _designation("en", "Alpha FSN", use="900000000000003001"),
                    _designation("en", "Alpha synonym", use="900000000000013009"),
                    _designation("en", "Alpha no use"),
                ],
            }
        )
        assert extract_designations(params, ["en"])["en"] == "Alpha FSN"

    def test_skips_incomplete_designations(self):
        params = KeyedParameters.model_validate(
            {
                "resourceType": "Parameters",
                "parameter": [
                    {"name": "designation", "part": [{"name": "value", "valueString": "No language"}]},
                    {"name": "designation", "part": [{"name": "language", "valueCode": "de"}]},
                ],
            }
        )
        assert extract_designations(params, ["de"]) == {}


class TestDesignationResolver:
    def test_prefetch_then_get_uses_cache(self, term_src, db_path):
        with _resolver(term_src, db_path) as resolver:
            resolver.prefetch([(SYSTEM, "a", None), (SYSTEM, "b", None), (SYSTEM, "a", None)])
            assert len(term_src.lookups) == 2
            assert resolver.get(SYSTEM, "a") == {DEFAULT_DISPLAY_KEY: "Alpha", "de": "Alfa"}
            assert resolver.get(SYSTEM, "b", "1") == {DEFAULT_DISPLAY_KEY: "Beta"}
            assert len(term_src.lookups) == 2
            assert all(lookup["version"] == "1" for lookup in term_src.lookups)
            assert all(lookup["useSupplement"] == ["http://example.org/supp-de|1.0"] for lookup in term_src.lookups)

    def test_cache_persists_between_instances(self, term_src, db_path):
        with _resolver(term_src, db_path) as resolver:
            resolver.prefetch([(SYSTEM, "a", None)])
        with _resolver(term_src, db_path) as resolver:
            assert resolver.get(SYSTEM, "a")["de"] == "Alfa"
        assert len(term_src.lookups) == 1

    def test_get_looks_up_uncached_concept(self, term_src, db_path):
        with _resolver(term_src, db_path) as resolver:
            assert resolver.get(SYSTEM, "a")["de"] == "Alfa"
            assert resolver.get(SYSTEM, "a")["de"] == "Alfa"
        assert len(term_src.lookups) == 1

    def test_not_found_is_cached(self, term_src, db_path):
        with _resolver(term_src, db_path) as resolver:
            assert resolver.get(SYSTEM, "unknown") is None
        with _resolver(term_src, db_path) as resolver:
            assert resolver.get(SYSTEM, "unknown") is None
            resolver.prefetch([(SYSTEM, "unknown", None)])
        assert len(term_src.lookups) == 1

    def test_transient_failure_is_not_cached(self, term_src, db_path):
        term_src.transient_failures.add("a")
        with _resolver(term_src, db_path) as resolver:
            assert resolver.get(SYSTEM, "a") is None
            term_src.transient_failures.clear()
            assert resolver.get(SYSTEM, "a")["de"] == "Alfa"
        assert len(term_src.lookups) == 2

    def test_unversioned_request_uses_newest_version(self, term_src, db_path):
        with _resolver(term_src, db_path) as resolver:
            assert resolver.get(SYSTEM, "a")[DEFAULT_DISPLAY_KEY] == "Alpha"
        term_src.latest_version = "2"
        with _resolver(term_src, db_path) as resolver:
            assert resolver.get(SYSTEM, "a")[DEFAULT_DISPLAY_KEY] == "Alpha v2"
            # Rows of the previous version are retained
            assert resolver.get(SYSTEM, "a", "1")[DEFAULT_DISPLAY_KEY] == "Alpha"
        assert [lookup["version"] for lookup in term_src.lookups] == ["1", "2"]

    def test_latest_version_is_resolved_once(self, term_src, db_path):
        with _resolver(term_src, db_path) as resolver:
            resolver.get(SYSTEM, "a")
            resolver.get(SYSTEM, "b")
            resolver.prefetch([(SYSTEM, "a", None)])
        assert term_src.code_system_calls == 1

    @pytest.mark.parametrize("latest_version", [None, ""])
    def test_unresolvable_version_raises(self, db_path, latest_version):
        src = FakeTerminologySource(latest_version=latest_version)
        with _resolver(src, db_path) as resolver, pytest.raises(UnresolvableCodeSystemVersionError):
            resolver.get(SYSTEM, "a")

    def test_unknown_code_system_raises(self, term_src, db_path):
        with _resolver(term_src, db_path) as resolver, pytest.raises(UnresolvableCodeSystemVersionError):
            resolver.get("http://example.org/unknown", "a")
        assert term_src.lookups == []

    def test_supplement_applicability(self, term_src, db_path):
        term_src.supplements = [
            _supplement("http://example.org/supp-all", "1", SYSTEM),
            _supplement("http://example.org/supp-v1", "1", f"{SYSTEM}|1"),
            _supplement("http://example.org/supp-v2", None, f"{SYSTEM}|2"),
            _supplement("http://example.org/supp-other", "1", "http://example.org/other"),
        ]
        with _resolver(term_src, db_path) as resolver:
            assert resolver.supplements(SYSTEM, "1") == (
                "http://example.org/supp-all|1",
                "http://example.org/supp-v1|1",
            )
            assert resolver.supplements(SYSTEM, "2") == (
                "http://example.org/supp-all|1",
                "http://example.org/supp-v2",
            )
            assert resolver.supplements(SYSTEM, "3") == ("http://example.org/supp-all|1",)

    def test_changed_supplements_invalidate_cache(self, term_src, db_path):
        with _resolver(term_src, db_path) as resolver:
            resolver.prefetch([(SYSTEM, "a", None), (SYSTEM, "b", None)])
        term_src.supplements.append(_supplement("http://example.org/supp-en", "1", SYSTEM))
        term_src.supplement_designations["http://example.org/supp-en|1"] = {"b": [("en", "Beta EN")]}
        with _resolver(term_src, db_path) as resolver:
            assert resolver.get(SYSTEM, "b") == {DEFAULT_DISPLAY_KEY: "Beta", "en": "Beta EN"}
            assert resolver.get(SYSTEM, "a") == {DEFAULT_DISPLAY_KEY: "Alpha", "de": "Alfa"}
        assert len(term_src.lookups) == 4
        assert term_src.lookups[-1]["useSupplement"] == [
            "http://example.org/supp-de|1.0",
            "http://example.org/supp-en|1",
        ]

    def test_unchanged_context_keeps_cache(self, term_src, db_path):
        with _resolver(term_src, db_path) as resolver:
            resolver.prefetch([(SYSTEM, "a", None)])
        term_src.supplements.append(_supplement("http://example.org/supp-v2", "1", f"{SYSTEM}|2"))
        with _resolver(term_src, db_path) as resolver:
            resolver.get(SYSTEM, "a")
        assert len(term_src.lookups) == 1

    def test_changed_languages_invalidate_cache(self, term_src, db_path):
        with _resolver(term_src, db_path) as resolver:
            resolver.prefetch([(SYSTEM, "a", None)])
        with DesignationResolver(term_src, db_path, ["de"]) as resolver:
            resolver.get(SYSTEM, "a")
        assert len(term_src.lookups) == 2

    def test_get_display_element(self, term_src, db_path):
        with _resolver(term_src, db_path) as resolver:
            element = resolver.get_display_element(SYSTEM, "a")
            assert element.original == "Alpha"
            assert [(t.language, t.value) for t in element.translations] == [("de", "Alfa"), ("en", None)]
            assert resolver.get_display_element(SYSTEM, "unknown") is None
