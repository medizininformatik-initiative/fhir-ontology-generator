from __future__ import annotations

import json
import os
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple, TypeVar
from urllib.parse import urljoin

from fhir.resources.R4B.bundle import Bundle
from fhir.resources.R4B.codesystem import CodeSystem
from fhir.resources.R4B.coding import Coding
from fhir.resources.R4B.conceptmap import ConceptMap
from fhir.resources.R4B.parameters import ParametersParameter, Parameters
from fhir.resources.R4B.valueset import ValueSet, ValueSetExpansionContains
from pydantic import BaseModel
from requests import Response
from requests.sessions import Session

from dataportal_generator.common.cache import disk_cache_method
from dataportal_generator.common.log.functions import get_logger
from dataportal_generator.common.model.fhir.parameters import KeyedParameters
from dataportal_generator.common.model.fhir.pydantic import construct_model
from dataportal_generator.common.model.terminology import TermCode, TreeMap, TermEntryNode

if TYPE_CHECKING:
    # Import only for type checking to avoid a circular import with ``model.project``
    from dataportal_generator.common.model.project import Project

_logger = get_logger(__name__)

T = TypeVar("T", bound=BaseModel)

TERM_SRC_PUBLIC_KEY_ENV_VAR = "TERMINOLOGY_SRC_PUBLIC_KEY"
TERM_SRC_PRIVATE_KEY_ENV_VAR = "TERMINOLOGY_SRC_PRIVATE_KEY"


def _check_and_parse_response(resp: Response, res_type_cls: type[T]) -> T:
    resp.raise_for_status()
    return res_type_cls.model_validate_json(resp.content)


def _remove_non_direct_ancestors(parents: list[str], input_map: dict):
    """
    Removes all ancestors of a node that are not direct ancestors.
    :param parents: List of parents of a concept
    :param input_map: Closure map of the value set
    """
    if len(parents) < 2:
        return
    parents_copy = parents.copy()
    for parent in parents_copy:
        if parent in input_map:
            parent_parents = input_map[parent]
            for elem in parents_copy:
                if elem in parent_parents and elem in parents:
                    parents.remove(elem)


def build_lookup_parameters(
    system: str,
    code: str,
    version: str | None = None,
    properties: Sequence[str] = ("*",),
    use_supplements: Sequence[str] = (),
    display_language: str | None = None,
) -> Parameters:
    """
    Builds the input ``Parameters`` resource of a ``CodeSystem/$lookup`` operation, e.g. for use with
    ``TerminologySource.batch_lookup``

    :param system: URL of the code system
    :param code: Code to look up
    :param version: (Optional) version of the code system
    :param properties: Properties to request. Defaults to all properties (``*``)
    :param use_supplements: Canonicals of code system supplements the server should apply (``useSupplement``)
    :param display_language: (Optional) language the display should be returned in
    :return: ``Parameters`` resource
    """
    parameter: list[dict[str, str]] = [
        {"name": "system", "valueUri": system},
        {"name": "code", "valueCode": code},
    ]
    if version:
        parameter.append({"name": "version", "valueString": version})
    parameter.extend({"name": "property", "valueCode": p} for p in properties)
    parameter.extend({"name": "useSupplement", "valueCanonical": s} for s in use_supplements)
    if display_language:
        parameter.append({"name": "displayLanguage", "valueCode": display_language})
    return Parameters.model_validate({"resourceType": "Parameters", "parameter": parameter})


def _sum_concept_in_vs_expansion_contains(contains: list[ValueSetExpansionContains]) -> int:
    return sum(1 + (_sum_concept_in_vs_expansion_contains(c.contains) if c.contains else 0) for c in contains)


class LookupResult(NamedTuple):
    """
    Result of a single ``CodeSystem/$lookup`` operation within a batch
    """

    status: str
    """HTTP status of the batch entry response (may be empty if the server did not provide one)"""
    parameters: KeyedParameters | None
    """Output parameters or ``None`` if the lookup failed"""

    @property
    def definitive(self) -> bool:
        """
        :return: ``True`` if the outcome will not change when the lookup is repeated, i.e. it succeeded or failed due
                 to the request itself (``4xx``, e.g. unknown code). Server-side failures (``5xx``) are transient
        """
        return self.parameters is not None or self.status.startswith("4")


class TerminologySource:
    _DEFAULT_HEADERS = {
        "Content-Type": "application/fhir+json",
        "Accept": "application/fhir+json"
    }

    def __init__(self, project: Project):
        self.__project = project
        term_src_conf = self.__project.config.terminology_source
        if ssl_conf := term_src_conf.ssl:
            cert = (ssl_conf.public, ssl_conf.private)
        elif (public := os.environ.get(TERM_SRC_PUBLIC_KEY_ENV_VAR)) and (private := os.environ.get(TERM_SRC_PRIVATE_KEY_ENV_VAR)):
            cert = (public, private)
        else:
            cert = None
        self.__base_url = str(term_src_conf.base_url)
        if not self.__base_url.endswith("/"):
            self.__base_url = self.__base_url + "/"
        self.__session = Session()
        self.__session.cert = cert
        self.__session.headers.update(self._DEFAULT_HEADERS)

    def __del__(self):
        if hasattr(self, "_TerminologySource__session"):
            self.__session.close()

    def init_closure(self, closure_name: str | None = None) -> ConceptMap:
        """
        Initializes a closure on the terminology server

        :param closure_name: Name of the closure to initialize. If ``None`` a random UUID will be used
        :return: ``ConceptMap`` instance representing the closure
        """
        name = closure_name if closure_name else str(uuid.uuid4())
        parameters = Parameters(
            parameter=[ParametersParameter(name="name", valueString=name)]
        )
        resp = self.__session.post(urljoin(self.__base_url, "$closure"), data=parameters.model_dump_json())
        return _check_and_parse_response(resp, ConceptMap)

    def closure(self, concepts: Iterable[Coding], closure_name: str | None = None,
                init_closure: bool = True) -> ConceptMap:
        """
        Returns the closure map of a set of term codes.

        :param concepts: Set of concepts with potential hierarchical relations among them
        :param closure_name: Identifier of the closure table to invoke closure operation on
        :param init_closure: If ``True`` a new closure with the provided name will be created
        :return: Closure map of the concepts
        """
        # The name is generated here since the server is not guaranteed to return it in the response
        closure_name = closure_name if closure_name else str(uuid.uuid4())
        if init_closure:
            self.init_closure(closure_name)
        parameters = Parameters(
            parameter=[ParametersParameter(name="name", valueString=closure_name)]
        )
        for c in concepts:
            parameters.parameter.append(
                ParametersParameter(name="concept", valueCoding=c)
            )
        resp = self.__session.post(urljoin(self.__base_url, "$closure"), data=parameters.model_dump_json())
        return _check_and_parse_response(resp, ConceptMap)

    def closure_map(self, system: str, version: str | None, concepts: Iterable[tuple[str, str]]) -> TreeMap:
        """
        Builds a closure table from the provided concepts and returns a tree map of it.

        :param system: Code system URL
        :param version: Code system version
        :param concepts: Iterable of tuples containing code and display values
        :return: ``TreeMap`` object representing the closure table
        """
        term_codes = [TermCode(system=system, code=t[0], display=t[1], version=version) for t in concepts]
        treemap: TreeMap = TreeMap(
            entries={term_code.code: TermEntryNode(term_code=term_code) for term_code in term_codes},
            system=system,
            version=version,
        )
        _logger.debug("Building closure table")
        if groups := self.closure(term_codes, init_closure=True).group:
            if len(groups) > 1:
                raise NotImplementedError(
                    "Multiple groups in closure map are currently not supported."
                )
            _logger.debug("Building tree map")
            for group in groups:
                mapping = group.element
                subsumption_map = defaultdict(list)
                for item in mapping:
                    for target in item.target:
                        if target.code is not None:
                            subsumption_map[item.code].append(target.code)
                        else:
                            _logger.warning(
                                f"Coding [system={group.source}, code={item.code}] "
                                f"has no target coding for system '{group.target}' and will not be "
                                f"added [equivalence={target.equivalence}, "
                                f"comment='{target.comment}']"
                            )
                for parents in subsumption_map.values():
                    _remove_non_direct_ancestors(parents, subsumption_map)
                for (
                        node,
                        parents,
                ) in subsumption_map.items():
                    treemap.entries[node].parents += parents
                    for parent in parents:
                        treemap.entries[parent].children.append(node)
        return treemap

    def value_set(self, url: str | None = None, version: str | None = None, canonical: str | None = None) -> ValueSet | None:
        """
        Searches for matching value sets in the terminology data source

        :param url: URL of the value set. Required unless ``canonical`` is provided
        :param version: (Optional) version of the value set. If ``None`` the latest version is returned
        :param canonical: (Optional) canonical URL of the value set
        :return: The matching ``ValueSet`` resource or ``None`` if not found.
        """
        if canonical:
            split = canonical.split("|", maxsplit=1)
            url = split[0]
            version = split[1] if len(split) > 1 else None
        else:
            assert url is not None, "Either 'url' or 'canonical' must be provided"
        params = {"url": url}
        if version:
            params["version"] = version
        # Relative path since an absolute one would discard any path component of the base URL
        resp = self.__session.get(urljoin(self.__base_url, "ValueSet"), params=params)
        bundle = _check_and_parse_response(resp, Bundle)
        if not bundle.entry:
            return None
        return max((entry.resource for entry in bundle.entry), key=lambda vs: vs.version or "")

    def _expand_value_set_with_offset(self, url: str, version: str | None = None, offset: int = 0) -> ValueSet:
        params = {"url": url}
        if version:
            params["valueSetVersion"] = version
        params["offset"] = offset
        resp = self.__session.get(urljoin(self.__base_url, "ValueSet/$expand"), params=params)
        # We cannot use pydantic validation here since ValueSet instances returned by the ValueSet-expand operation do
        # not contain the status field that is normally required
        resp.raise_for_status()
        return construct_model(ValueSet, **resp.json())

    def expand_value_set(self, url: str, version: str | None = None) -> ValueSet:
        """
        Expands a value set using the ``$expand`` operation of the terminology data source

        :param url: URL of the value set
        :param version: (Optional) version of the value set. If ``None`` the server determines the version to expand
        :return: ``ValueSet`` resource containing the expansion
        """
        vs = self._expand_value_set_with_offset(url, version, 0)
        expansion = vs.expansion
        total = expansion.total
        offset = _sum_concept_in_vs_expansion_contains(expansion.contains)
        while total > offset:
            vs_part = self._expand_value_set_with_offset(url, version, offset)
            expansion_part = vs_part.expansion
            expansion.contains.extend(expansion_part.contains)
            offset += _sum_concept_in_vs_expansion_contains(expansion_part.contains)
        return vs

    def code_system(self, url: str, version: str | None = None) -> CodeSystem | None:
        """
        Searches for a matching code system in the terminology data source. Only the summary is requested since the
        concepts of (potentially large) code systems are not needed

        :param url: URL of the code system
        :param version: (Optional) version of the code system. If ``None`` the latest version is returned
        :return: The matching ``CodeSystem`` resource (summary) or ``None`` if not found
        """
        params = {"url": url, "_summary": "true"}
        if version:
            params["version"] = version
        resp = self.__session.get(urljoin(self.__base_url, "CodeSystem"), params=params)
        bundle = _check_and_parse_response(resp, Bundle)
        if not bundle.entry:
            return None
        return max((entry.resource for entry in bundle.entry), key=lambda cs: cs.version or "")

    def lookup_code(
        self,
        system: str,
        code: str,
        version: str | None = None,
        properties: Sequence[str] = ("*",),
        use_supplements: Sequence[str] = (),
        display_language: str | None = None,
    ) -> KeyedParameters | None:
        """
        Looks up a code in the terminology data source

        :param system: URL of the code system
        :param code: Code to look up
        :param version: (Optional) version of the code system. If ``None`` the latest version is used
        :param properties: Properties to request. Defaults to all properties (``*``)
        :param use_supplements: Canonicals of code system supplements the server should apply (``useSupplement``)
        :param display_language: (Optional) language the display should be returned in
        :return: ``KeyedParameters`` instance representing the code or ``None`` if not found
        """
        params: dict[str, str | list[str]] = {"system": system, "code": code}
        if properties:
            params["property"] = list(properties)
        if use_supplements:
            params["useSupplement"] = list(use_supplements)
        if version:
            params["version"] = version
        if display_language:
            params["displayLanguage"] = display_language
        resp = self.__session.get(urljoin(self.__base_url, "CodeSystem/$lookup"), params=params)
        if resp.status_code == 404:
            return None
        return _check_and_parse_response(resp, KeyedParameters)

    def batch_lookup(
        self, requests: Sequence[Parameters], chunk_size: int = 1_000
    ) -> list[KeyedParameters | None]:
        """
        Performs ``CodeSystem/$lookup`` operations in batch (``Bundle`` of type ``batch``) against the terminology
        data source. The requests are split into chunks of at most ``chunk_size`` entries

        :param requests: Input ``Parameters`` resources of the individual lookup operations
        :param chunk_size: Maximum number of lookups per batch request
        :return: Results in the order of ``requests``. Failed lookups (e.g. unknown codes) are represented by ``None``
        """
        return [r.parameters for r in self.batch_lookup_with_status(requests, chunk_size)]

    def batch_lookup_with_status(
        self, requests: Sequence[Parameters], chunk_size: int = 1_000
    ) -> list[LookupResult]:
        """
        Same as ``batch_lookup`` but additionally reports the HTTP status of each individual lookup so callers can
        distinguish definitive failures (e.g. unknown codes, ``4xx``) from transient ones (``5xx``)

        :param requests: Input ``Parameters`` resources of the individual lookup operations
        :param chunk_size: Maximum number of lookups per batch request
        :return: Results in the order of ``requests``
        """
        results: list[LookupResult] = []
        failure_cnt = 0
        for i in range(0, len(requests), chunk_size):
            chunk = requests[i : i + chunk_size]
            bundle = {
                "resourceType": "Bundle",
                "type": "batch",
                "entry": [
                    {
                        "resource": p.model_dump(mode="json", exclude_none=True),
                        "request": {"method": "POST", "url": "CodeSystem/$lookup"},
                    }
                    for p in chunk
                ],
            }
            resp = self.__session.post(self.__base_url, data=json.dumps(bundle))
            resp.raise_for_status()
            entries = resp.json().get("entry", [])
            if len(entries) != len(chunk):
                raise ValueError(
                    f"Batch response entry count does not match request [expected={len(chunk)}, "
                    f"actual={len(entries)}]"
                )
            for entry in entries:
                resource = entry.get("resource") or {}
                status = str(entry.get("response", {}).get("status", ""))
                if resource.get("resourceType") == "Parameters" and (not status or status.startswith("2")):
                    results.append(LookupResult(status, KeyedParameters.model_validate(resource)))
                else:
                    results.append(LookupResult(status, None))
                    if not status.startswith("404"):
                        failure_cnt += 1
                        _logger.debug(f"Lookup failed [status={status!r}]. Details:\n{resource}")
        if failure_cnt > 0:
            _logger.warning(
                f"{failure_cnt}/{len(requests)} lookups failed. Change log level to 'debug' to view details"
            )
        return results

    def search_code_systems(self, params: dict[str, str]) -> list[CodeSystem]:
        code_systems = []
        resp = self.__session.get(urljoin(self.__base_url, "CodeSystem"), params=params)
        while True:
            resp.raise_for_status()
            bundle = resp.json()
            code_systems.extend(
                construct_model(CodeSystem, **e["resource"])
                for e in bundle.get("entry", [])
                if e.get("resource", {}).get("resourceType") == "CodeSystem"
            )
            next_url = next((link["url"] for link in bundle.get("link", []) if link.get("relation") == "next"), None)
            if not next_url:
                return code_systems
            resp = self.__session.get(next_url)

