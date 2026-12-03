"""
Resolution of code system concept designations (display values) in a set of supported languages.

Designations are retrieved from a FHIR terminology server via ``CodeSystem/$lookup`` with all code system supplements
of the respective code system (version) applied. Results are cached in a SQLite database so that repeated runs (e.g.
in CI pipelines with a persisted cache directory) do not have to look up concepts again. The cache of a code system
version is invalidated automatically if the set of applicable supplements or the requested languages change.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from itertools import batched
from pathlib import Path
from typing import TYPE_CHECKING, Self

from cachetools import LRUCache

from dataportal_generator.common.error.translation import (
    UnresolvableCodeSystemVersionError,
)
from dataportal_generator.common.log.functions import get_logger
from dataportal_generator.common.model.fhir.parameters import KeyedParameters
from dataportal_generator.common.model.localization import (
    Translation,
    TranslationDisplayElement,
)
from dataportal_generator.common.terminology import build_lookup_parameters

if TYPE_CHECKING:
    from fhir.resources.R4B.codesystem import CodeSystem

    from dataportal_generator.common.terminology import TerminologySource

_logger = get_logger(__name__)

DEFAULT_DISPLAY_KEY = "default"
"""Key under which the concept's (non-language specific) display is stored in resolved designation maps"""

_SQL_PARAM_CHUNK_SIZE = 500
_MISSING = object()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS context (
    system      TEXT NOT NULL,
    version     TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    PRIMARY KEY (system, version)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS concept (
    system       TEXT NOT NULL,
    version      TEXT NOT NULL,
    code         TEXT NOT NULL,
    designations TEXT,
    PRIMARY KEY (system, version, code)
) WITHOUT ROWID;
"""


def extract_designations(
    params: KeyedParameters, languages: Iterable[str], fuzzy: bool = True
) -> dict[str, str]:
    """
    Extracts language specific designations from the output of a ``CodeSystem/$lookup`` operation. Designations are
    selected solely based on their language, the ``use`` code is not considered. If multiple designations match a
    language, an exact match of the language code is preferred over a match of a regional variant (e.g. ``de`` over
    ``de-DE``). Otherwise, the first matching designation (in document order) is selected

    :param params: Output parameters of the lookup operation
    :param languages: Language codes to extract designations for
    :param fuzzy: If ``True`` regional variants of a language code match as well (``^{language}(-\\S+)?$``)
    :return: Mapping of language codes to designation values. The concept's display (if present) is added under the
             key ``DEFAULT_DISPLAY_KEY``
    """
    result: dict[str, str] = {}
    if (display := params.get_value("display")) is not None:
        result[DEFAULT_DISPLAY_KEY] = display
    languages = list(dict.fromkeys(languages))
    best_rank: dict[str, int] = {}
    for designation in params.get_all("designation"):
        lang = designation.get_value("language")
        value = designation.get_value("value")
        if not lang or value is None:
            continue
        lang_folded = lang.casefold()
        for language in languages:
            target = language.casefold()
            if lang_folded == target:
                rank = 0
            elif fuzzy and re.fullmatch(rf"{re.escape(target)}-\S+", lang_folded):
                rank = 1
            else:
                continue
            if rank < best_rank.get(language, 2):
                best_rank[language] = rank
                result[language] = value
    return result


def _supplement_target(cs: CodeSystem) -> tuple[str, str | None]:
    url, _, version = (cs.supplements or "").partition("|")
    return url, version or None


def _canonical(cs: CodeSystem) -> str:
    return cs.url + (f"|{cs.version}" if cs.version else "")


def _discover_supplements(terminology_src: TerminologySource) -> dict[str, list[CodeSystem]]:
    """
    Discovers all code system supplements managed by a terminology data source and groups them according to the code
    system they supplement
    """
    all_supplements = terminology_src.search_code_systems({"content-mode": "supplement"})
    supplement_map = defaultdict(list)
    for suppl in all_supplements:
        supplement_map[suppl.supplements].append(suppl)
    _logger.debug(f"Discovered {len(all_supplements)} in the terminology data source")
    return supplement_map

class DesignationResolver:
    """
    Resolves designations of code system concepts in a fixed set of languages using a terminology source and caches
    them in a SQLite database.

    Every cache entry is associated with a concrete code system version. Requests without a version resolve to the
    newest version available in the terminology source. Supplements without a version in their ``supplements``
    element apply to all versions of the supplemented code system, versioned ones only to the targeted version.

    Use ``prefetch`` to resolve large numbers of concepts efficiently (batched lookups) and ``get`` to retrieve the
    designations of individual concepts.
    """

    def __init__(
        self,
        term_src: TerminologySource,
        db_path: str | Path,
        languages: Sequence[str],
        chunk_size: int = 1_000,
        memory_cache_size: int = 100_000,
    ):
        """
        :param term_src: Terminology source to look up concepts with
        :param db_path: Location of the SQLite cache database. Parent directories are created if necessary
        :param languages: Language codes to resolve designations for
        :param chunk_size: Maximum number of lookups per batch request (results are persisted after each chunk)
        :param memory_cache_size: Maximum number of entries in the in-process LRU cache in front of the database
        """
        if not languages:
            raise ValueError("At least one language has to be provided")
        self.__term_src = term_src
        self.__languages = tuple(dict.fromkeys(languages))
        self.__chunk_size = chunk_size
        self.__memory_cache: LRUCache = LRUCache(maxsize=memory_cache_size)
        self.__latest_versions: dict[str, str] = {}
        self.__supplements: dict[str, list[CodeSystem]] = _discover_supplements(self.__term_src)
        self.__contexts: dict[tuple[str, str], tuple[str, ...]] = {}

        db_path = Path(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.__db = sqlite3.connect(db_path)
        self.__db.execute("PRAGMA journal_mode=WAL")
        self.__db.execute("PRAGMA synchronous=NORMAL")
        self.__db.executescript(_SCHEMA)
        self.__db.commit()

    @property
    def languages(self) -> tuple[str, ...]:
        return self.__languages

    def close(self):
        if (db := getattr(self, "_DesignationResolver__db", None)) is not None:
            db.close()
            self.__db = None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def __del__(self):
        self.close()

    def resolve_version(self, system: str, version: str | None = None) -> str:
        """
        Resolves the code system version to use. If no version is provided, the newest version available in the
        terminology source is used (determined once per instance)

        :param system: URL of the code system
        :param version: (Optional) version of the code system
        :return: Concrete code system version
        :raises UnresolvableCodeSystemVersionError: If the code system or its version cannot be determined
        """
        if version:
            return version
        if (latest := self.__latest_versions.get(system)) is None:
            cs = self.__term_src.code_system(system)
            if cs is None:
                raise UnresolvableCodeSystemVersionError(
                    f"Code system {system!r} is not available in the terminology source"
                )
            if not cs.version:
                raise UnresolvableCodeSystemVersionError(
                    f"Code system {system!r} in the terminology source does not specify a version"
                )
            latest = self.__latest_versions[system] = cs.version
        return latest

    def supplements(self, system: str, version: str) -> tuple[str, ...]:
        """
        Determines the canonicals of all supplements applicable to the given code system version. As a side effect,
        cached designations of the code system version are invalidated if the applicable supplements (or the
        resolver's languages) changed since they were resolved

        :param system: URL of the code system
        :param version: Concrete version of the code system
        :return: Sorted canonicals (``url|version``) of the applicable supplements
        """
        key = (system, version)
        if (canonicals := self.__contexts.get(key)) is not None:
            return canonicals
        all_supplements = self.__supplements.get(system, [])
        canonicals = tuple(
            sorted(
                {
                    _canonical(cs)
                    for cs in all_supplements
                    if _supplement_target(cs)[0] == system and _supplement_target(cs)[1] in (None, version)
                }
            )
        )
        fingerprint = hashlib.sha256(
            json.dumps({"supplements": canonicals, "languages": sorted(self.__languages)}).encode()
        ).hexdigest()
        row = self.__db.execute(
            "SELECT fingerprint FROM context WHERE system = ? AND version = ?", key
        ).fetchone()
        if row is None or row[0] != fingerprint:
            if row is not None:
                _logger.info(
                    f"Translation context of code system '{system}|{version}' changed. Invalidating cached "
                    f"designations [supplements={list(canonicals)}]"
                )
                self.__memory_cache.clear()
            with self.__db:
                self.__db.execute("DELETE FROM concept WHERE system = ? AND version = ?", key)
                self.__db.execute(
                    "INSERT OR REPLACE INTO context (system, version, fingerprint) VALUES (?, ?, ?)",
                    (system, version, fingerprint),
                )
        self.__contexts[key] = canonicals
        return canonicals

    def _cached_codes(self, system: str, version: str, codes: Sequence[str]) -> set[str]:
        cached = set()
        for chunk in batched(codes, _SQL_PARAM_CHUNK_SIZE):
            placeholders = ",".join("?" * len(chunk))
            cached.update(
                r[0]
                for r in self.__db.execute(
                    f"SELECT code FROM concept WHERE system = ? AND version = ? AND code IN ({placeholders})",
                    (system, version, *chunk),
                )
            )
        return cached

    def prefetch(self, codings: Iterable[tuple[str, str, str | None]]):
        """
        Resolves and caches the designations of all provided concepts that are not cached yet using batched lookups.
        Lookups failing due to the request (``4xx``, e.g. unknown codes) are cached as not found, transient failures
        (``5xx``) are not cached and will be retried on the next call

        :param codings: Tuples of code system URL, code, and (optional) code system version
        """
        groups: dict[tuple[str, str], dict[str, None]] = defaultdict(dict)
        for system, code, version in codings:
            groups[(system, self.resolve_version(system, version))][code] = None
        for (system, version), codes in groups.items():
            supplements = self.supplements(system, version)
            cached = self._cached_codes(system, version, list(codes))
            missing = [c for c in codes if c not in cached]
            if not missing:
                continue
            _logger.debug(
                f"Resolving designations of {len(missing)} concept(s) of code system '{system}|{version}' "
                f"[supplements={list(supplements)}]"
            )
            for chunk in batched(missing, self.__chunk_size):
                requests = [
                    build_lookup_parameters(
                        system, code, version, properties=("designation",), use_supplements=supplements
                    )
                    for code in chunk
                ]
                results = self.__term_src.batch_lookup_with_status(requests, chunk_size=self.__chunk_size)
                rows = [
                    (
                        system,
                        version,
                        code,
                        json.dumps(extract_designations(result.parameters, self.__languages))
                        if result.parameters is not None
                        else None,
                    )
                    for code, result in zip(chunk, results)
                    if result.definitive
                ]
                with self.__db:
                    self.__db.executemany(
                        "INSERT OR REPLACE INTO concept (system, version, code, designations) VALUES (?, ?, ?, ?)",
                        rows,
                    )

    def _read(self, system: str, version: str, code: str) -> object:
        row = self.__db.execute(
            "SELECT designations FROM concept WHERE system = ? AND version = ? AND code = ?",
            (system, version, code),
        ).fetchone()
        if row is None:
            return _MISSING
        return json.loads(row[0]) if row[0] is not None else None

    def get(self, system: str, code: str, version: str | None = None) -> Mapping[str, str] | None:
        """
        Retrieves the designations of a concept. If the concept is not cached yet, it is looked up individually. Use
        ``prefetch`` beforehand when resolving many concepts. The returned mapping must not be modified

        :param system: URL of the code system
        :param code: Code of the concept
        :param version: (Optional) code system version. If ``None`` the newest available version is used
        :return: Mapping of language codes to designation values (plus the concept's display under
                 ``DEFAULT_DISPLAY_KEY``) or ``None`` if the concept could not be found
        """
        version = self.resolve_version(system, version)
        key = (system, version, code)
        if (value := self.__memory_cache.get(key, _MISSING)) is not _MISSING:
            return value
        self.supplements(system, version)
        if (value := self._read(system, version, code)) is _MISSING:
            self.prefetch([(system, code, version)])
            if (value := self._read(system, version, code)) is _MISSING:
                # Transient failure => do not remember the result
                return None
        self.__memory_cache[key] = value
        return value

    def get_display_element(
        self, system: str, code: str, version: str | None = None
    ) -> TranslationDisplayElement | None:
        """
        Same as ``get`` but returns the result as ``TranslationDisplayElement`` with one translation per language

        :return: ``TranslationDisplayElement`` instance or ``None`` if the concept could not be found or has no
                 display
        """
        designations = self.get(system, code, version)
        if not designations or (original := designations.get(DEFAULT_DISPLAY_KEY)) is None:
            return None
        return TranslationDisplayElement(
            original=original,
            translations=[Translation(language=lang, value=designations.get(lang)) for lang in self.__languages],
        )

    def get_display(self, system: str, code: str, version: str | None) -> str:
        """
        Same as ``get`` but returns just the default display value specified in the code system

        :param system: Code system URL
        :param code: Code string
        :param version: (Optional) version string
        :return: Display value string if available and ``None`` otherwise
        """
        # Default should never be missing
        return self.get(system, code, version)[DEFAULT_DISPLAY_KEY]
