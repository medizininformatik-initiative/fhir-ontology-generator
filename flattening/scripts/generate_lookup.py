import argparse
import json

from common.util.log.functions import get_logger
from common.util.project import Project
from flattening.core.flattening import (
    FlatteningLookupGenerator,
)
from flattening.model.FlatteningLookupModels import FlatteningLookupFile

_logger = get_logger(__file__)


def _setup_project(project_name: str) -> Project:
    """
    Setup function for the scripts project context

    :param project_name: Name of the project to generate for
    :return: `Project` instance representing the project context
    """
    project = Project(project_name)
    _logger.info("Preparing packages")
    project.package_manager.restore(inflate=True, lenient=True)
    return project


def _configure_argparser() -> argparse.ArgumentParser:
    """
    Configures the argument parser instance for this script

    :return: Configured `argparse.ArgumentParser` instance
    """
    parser = argparse.ArgumentParser(
        description="Generates the DSE element availability measure for any given project using its package scope and "
        "the profiles and elements actually supported in the DSE"
    )
    parser.add_argument(
        "-p",
        "--project",
        required=True,
        help="Project to generate DSE element availability for. The measure will include the profiles it depends on",
    )
    parser.add_argument(
        "-v",
        "--version",
        required=False,
        help="Version of the ontology this lookup file was generated with",
    )
    return parser


if __name__ == "__main__":
    arg_parser = _configure_argparser()
    args = arg_parser.parse_args()

    project = _setup_project(args.project)
    if not args.version and not project.config.version:
        arg_parser.error("You must provide a version either as a commandline parameter or through the project config")

    lookup_generator = FlatteningLookupGenerator(project)

    flattening_lookup_file: FlatteningLookupFile = FlatteningLookupFile(
        version = args.version or project.config.version,
        profiles = lookup_generator.generate_flattening_lookup(),
    )

    with open(
        project.output.flattening / "flatteningLookup.json", mode="w", encoding="utf-8"
    ) as f:
        json.dump(
            flattening_lookup_file.model_dump(exclude_none=True, by_alias=True),
            f,
            indent=2,
        )
