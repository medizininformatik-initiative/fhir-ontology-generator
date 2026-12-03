from argparse import ArgumentParser
from importlib.resources import files

from dataportal_generator.common.log.functions import get_logger
from dataportal_generator.common.model.project import Project

import dataportal_generator.export.database.resources as database_resources
from dataportal_generator.export.database import db_container_writer
from dataportal_generator.export.docker import postgres_container

_logger = get_logger(__name__)

_UI_PROFILE_PSQL_DB_CONTAINER_NAME = "dataportal-generator_export_uip_db"


def _configure_arg_parser() -> ArgumentParser:
    arg_parser = ArgumentParser()
    arg_parser.add_argument("-uip", "--ui-profiles", action="store_true", help="Generate UI profile database dump")
    arg_parser.add_argument("-pd", "--profile-details", action="store_true", help="Generate profile details database dump")
    arg_parser.add_argument(
        "-p",
        "--project",
        required=True,
        help="Project to merge ontology files for",
    )
    return arg_parser


def generate_ui_profile_db_dump(project: Project):
    dump_dir = project.output.generated_ontology.mkdirs("sql_scripts")
    _logger.info("Starting database Docker container")
    with (postgres_container(
            name=_UI_PROFILE_PSQL_DB_CONTAINER_NAME,
            environment={
                "POSTGRES_DB": "postgres",
                "POSTGRES_USER": "postgres",
                "POSTGRES_PASSWORD": "postgres",
            },
            volumes={
                str(dump_dir.absolute()): {
                    "bind": "/tmp/sql",
                    "mode": "rw",
                }
            },
    ) as db_container, db_container_writer(db_container) as db_writer):
        with files(database_resources).joinpath("init.sql").open(mode="rb") as init_script:
            db_writer.run_script(init_script.read())
        db_writer.write_and_link_ui_profiles(project)


def _main():
    args = _configure_arg_parser().parse_args()
    project = Project(path=args.project)
    if args.ui_profiles:
        generate_ui_profile_db_dump(project)
    if args.profile_details:
        pass


if __name__ == "__main__":
    _main()