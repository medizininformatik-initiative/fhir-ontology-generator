import abc
import os.path
from collections.abc import Mapping
from functools import cached_property
from pathlib import Path
from typing import Annotated, TypeVar

import dotenv
from pydantic import BaseModel, Field, ValidationError, computed_field

from dataportal_generator.common.config.project import ProjectConfig, parse_config_file
from dataportal_generator.common.designation import DesignationResolver
from dataportal_generator.common.fhir.package_manager import (
    FhirPackageManager,
    FirelyPackageManager,
    GitHubPackageManager,
    RepositoryPackageManager,
)
from dataportal_generator.common.log.functions import configure_logging, get_logger
from dataportal_generator.common.model.fhir.nav_structure_definition import (
    NavStructureDefinition,
)
from dataportal_generator.common.terminology import TerminologySource

_logger = get_logger(__name__)


class ProjectDir(BaseModel):
    path: Path = Field(
        strict=True,
        frozen=True,
        init=True,
        description="Path object pointing to the root directory of the project",
    )

    def __init__(self, path: str | Path, /, **kwargs):
        _path = Path(path).resolve()
        _path.mkdir(parents=True, exist_ok=True)
        super().__init__(path=_path, **kwargs)

    def __truediv__(self, other: str) -> Path:
        return self.path / other

    def mkdirs(self, *rel_path: str) -> Path:
        path = self.path / os.sep.join(rel_path)
        path.mkdir(parents=True, exist_ok=True)
        return path


D = TypeVar("D", bound="ProjectDir")


def _sub_dir(name: str, _path: Path, _cls: type[D] = ProjectDir) -> D:
    return _cls(_path / name)


class IODir(ProjectDir, abc.ABC):
    def __init__(self, path: Path, /, **kwargs):
        super().__init__(path, **kwargs)

    @computed_field
    @property
    def availability(self) -> ProjectDir:
        return _sub_dir("availability", self.path)

    @computed_field
    @property
    def flattening(self) -> ProjectDir:
        return _sub_dir("flattening", self.path)

    @computed_field
    @property
    def feature_selection(self) -> ProjectDir:
        return _sub_dir("feature_selection", self.path)

    @computed_field
    @property
    def cohort_selection(self) -> ProjectDir:
        return _sub_dir("cohort_selection", self.path)

    @computed_field
    @property
    def terminology(self) -> ProjectDir:
        return _sub_dir("terminology", self.path)

    @computed_field
    @property
    def translation(self) -> ProjectDir:
        return _sub_dir("translation", self.path)

    @computed_field
    @property
    def elastic(self) -> ProjectDir:
        return _sub_dir("elastic", self.path)


class InputDir(IODir):
    pass


class OutputDir(IODir):
    def __init__(self, path: Path, /, **kwargs):
        super().__init__(path, **kwargs)

    @computed_field
    @property
    def generated_ontology(self) -> ProjectDir:
        return _sub_dir("merged_ontology", self.path)


class Project(ProjectDir):
    """
    Utility class representing the project context. Instances provide safe access to the directory structure of a given
    project, its location on the filesystem, and environment variables.
    """

    name: Annotated[
        str,
        Field(
            strict=True,
            frozen=True,
            init=False,
            description="Name of the project, i.e. the name of its root directory in the projects directory",
        ),
    ]
    env: Annotated[
        Mapping[str, str],
        Field(
            frozen=True,
            init=False,
            description="Environment variables in the scope of the project",
        ),
    ]
    config: Annotated[ProjectConfig, Field(frozen=True)]
    path: Annotated[Path | None, Field(init_var=True)] = None

    @classmethod
    def any_of(
        cls, name: str | None = None, path: str | Path | None = None
    ) -> tuple[str, Path, Mapping[str, str], ProjectConfig]:
        if not name and not path:
            raise ValidationError(
                "At least one parameter has to be provided with a value other than 'None'"
            )
        # name & path
        if name is None:
            name = os.path.basename(path)
        else:
            if path is None:
                path = Path("projects", name)
        if isinstance(path, str):
            path = Path(path)
        # env
        dotenv.load_dotenv()
        env = os.environ
        # config
        project_config = None
        try:
            for fp in path.iterdir():
                if fp.is_file() and fp.stem == "config":
                    project_config = parse_config_file(fp)
                    break
        except OSError:
            pass
        if project_config is None:
            project_config = ProjectConfig()
        return name, path, env, project_config

    def __init__(self, name: str | None = None, path: str | Path | None = None):
        _name, _path, _env, _conf = self.any_of(name, path)
        super().__init__(_path, name=_name, env=_env, config=_conf)
        if not os.path.exists(self.path):
            raise FileNotFoundError(f"No project {self.name!r} exists @ {self.path!r}")
        configure_logging(self.path.resolve())

    @staticmethod
    def __create_dirs(path: Path):
        os.makedirs(path, exist_ok=True)

    @computed_field
    @property
    def input(self) -> InputDir:
        return _sub_dir("input", self.path, InputDir)

    @computed_field
    @property
    def output(self) -> OutputDir:
        return _sub_dir("output", self.path, OutputDir)

    @cached_property
    def package_manager(self) -> FhirPackageManager:
        manager_conf = self.config.fhir_packages.manager
        params = manager_conf.params
        if "package_dir" not in params:
            params = params.copy()
            params["package_dir"] = self.path
        match manager_conf.type:
            case "firely":
                return FirelyPackageManager(**params)
            case "repository":
                return RepositoryPackageManager(**params)
            case "github":
                return GitHubPackageManager(**params)
            case _:
                raise ValueError(
                    f"Unsupported FHIR package manager type '{manager_conf.type}'"
                )

    @cached_property
    def logs(self) -> Path:
        """
        Path to logs directory of the project

        :return: ``pathlib.Path`` object pointing to the logging directory
        """
        dir_path = self.path / "logs"
        dir_path.mkdir(parents=True, exist_ok=True)
        return dir_path

    def included_profiles(
        self, latest_only: bool = True
    ) -> list[NavStructureDefinition]:
        pattern = {"resourceType": "StructureDefinition", "kind": "resource"}
        return [
            res
            for pkg, res in self.package_manager.iterate_cache(
                index_pattern=pattern, latest_only=latest_only, skip_on_fail=True
            )
            if any(f.match(pkg, res) for f in self.config.profiles.include)
        ]

    @cached_property
    def terminology_src(self) -> TerminologySource:
        """
        Returns a ``TerminologySource`` instance for the project, which can be used to access the terminology server
        configured for the project.

        :return: ``TerminologySource`` instance
        """
        return TerminologySource(self)

    @cached_property
    def cache(self) -> Path:
        """
        Path to the cache directory of the project. Its content can be persisted between (CI) runs to avoid repeated
        expensive computations and requests

        :return: ``pathlib.Path`` object pointing to the cache directory
        """
        dir_path = self.path / ".cache"
        dir_path.mkdir(parents=True, exist_ok=True)
        return dir_path

    @cached_property
    def designation_resolver(self) -> DesignationResolver:
        """
        Returns a ``DesignationResolver`` instance for the project, resolving concept designations in the configured
        languages via the project's terminology source and caching them @
        ``<project>/.cache/terminology/designations.sqlite``

        :return: ``DesignationResolver`` instance
        """
        return DesignationResolver(
            self.terminology_src,
            self.cache / "terminology" / "designations.sqlite",
            self.config.terminology_source.languages,
        )
