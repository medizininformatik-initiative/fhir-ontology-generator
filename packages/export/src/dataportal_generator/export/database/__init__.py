import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from time import sleep

import psycopg
from dataportal_generator.cohort_selection.model.concept_tree import (
    CRITERION_IDENTIFIER_KEY,
)
from dataportal_generator.cohort_selection.model.ui import CriteriaSet, UIProfile
from dataportal_generator.cohort_selection.util.io import (
    load_concept_tree_group,
    load_criterion_definitions,
    load_criterion_mapping,
)
from dataportal_generator.common.constants.terminology import (
    NAMESPACE_CONTEXT_TERM_CODE,
)
from dataportal_generator.common.error import MissingRequirementError
from dataportal_generator.common.log.functions import get_logger
from dataportal_generator.common.model.project import Project
from dataportal_generator.common.model.terminology import TermCode
from docker.models.containers import Container

_logger = get_logger(__name__)


"""
creates the table TermCode:
system | code | version | display 
With the combination of system, code and version as primary key
"""
_STMT_CREATE_TABLE_TERMCODE = """
    CREATE TABLE IF NOT EXISTS termcode(
    id SERIAL PRIMARY KEY,
    system TEXT NOT NULL,
    code TEXT NOT NULL,
    version TEXT,
    UNIQUE NULLS NOT DISTINCT (system, code, version),
    display TEXT NOT NULL
    );
"""
_STMT_INSERT_INTO_TABLE_TERMCODE = (
    "INSERT INTO termcode (system, code, version, display) VALUES (%s, %s , %s, %s) ON CONFLICT (system, code, version) DO NOTHING;"
)

"""
creates the table UI_PROFILE:
id | name | UI_Profile 
With the combination of system, code and version as primary key
"""
_STMT_CREATE_TABLE_UI_PROFILE = """
    CREATE TABLE IF NOT EXISTS ui_profile(
    id         SERIAL PRIMARY KEY,
    name       TEXT NOT NULL,
    ui_profile JSON NOT NULL
    );
"""
_STMT_COPY_INTO_TABLE_UI_PROFILE = "COPY ui_profile (name, ui_profile) FROM STDIN (FORMAT BINARY);"

"""
creates the table CONTEXT:
system | code | display | version
With the combination of system and code as primary key
"""
_STMT_CREATE_TABLE_CONTEXT = """
    CREATE TABLE IF NOT EXISTS context(
    id SERIAL PRIMARY KEY,
    system TEXT NOT NULL,
    code TEXT NOT NULL,
    version TEXT,
    UNIQUE NULLS NOT DISTINCT (system, code, version),
    display TEXT NOT NULL
    );
"""
_STMT_INSERT_INTO_TABLE_CONTEXT = (
    "INSERT INTO context (system, code, version, display) VALUES (%s, %s, %s, %s) ON CONFLICT(system, code, version) DO NOTHING;"
)

"""
creates the table contextualized_termcode:
context_termcode_hash | context_id | termcode_id | ui_profile_id
"""
_STMT_CREATE_TABLE_CONTEXTUALIZED_TERMCODE = """
    CREATE TABLE IF NOT EXISTS contextualized_termcode(
    context_termcode_hash TEXT PRIMARY KEY,
    context_id            INTEGER NOT NULL,
    termcode_id           INTEGER NOT NULL,
    ui_profile_id         INTEGER NOT NULL,
    CONSTRAINT CONTEXT_ID_FK FOREIGN KEY (context_id)
        REFERENCES CONTEXT (id) ON DELETE CASCADE,
    CONSTRAINT CONCEPT_ID_FK FOREIGN KEY (termcode_id)
        REFERENCES termcode (id) ON DELETE CASCADE,
    CONSTRAINT ui_profile_id_fk FOREIGN KEY (ui_profile_id)
        REFERENCES ui_profile (id),
    UNIQUE (context_id, termcode_id)
    );
"""

_STMT_INSERT_INTO_TABLE_CONTEXTUALIZED_TERMCODE = """
INSERT INTO contextualized_termcode (context_termcode_hash, context_id, termcode_id, ui_profile_id) 
            SELECT %s, C.id, T.id, U.id
            FROM 
                (SELECT id FROM context WHERE system = %s AND code = %s AND version = %s) C,
                (SELECT id FROM termcode WHERE system = %s AND code = %s AND version = %s) T,
                (SELECT id FROM ui_profile WHERE name = %s) U
            ON CONFLICT (context_termcode_hash)
            DO UPDATE SET ui_profile_id = EXCLUDED.ui_profile_id;
"""

add_comment_on_context_termcode_hash = """
    COMMENT ON COLUMN contextualized_termcode.context_termcode_hash IS 'This value is hashed using UUID-V3 (MD5) from 
    the concatenated string of (context.system, context.code, context.version, termcode.system, termcode.code, 
    termcode.version), omitting null values for version and without any delimiters.';
"""


def _calculate_context_term_code_hash(context: TermCode, term_code: TermCode) -> str:
    """
    Calculates the hash for the context term code
    :param context: the context
    :param term_code: the term code
    :return: the hash
    """
    return str(
        uuid.uuid3(
            NAMESPACE_CONTEXT_TERM_CODE,
            f"{context.system}{context.code}{context.version if context.version else ''}"
            f"{term_code.system}{term_code.code}",
        )
    )


def _iter_concept_tree_group(project: Project, identifier: str) -> Iterator[TermCode]:
    """
    Iterates over the term codes of a concept tree group

    :param project: Project context
    :param identifier: Identifier of the concept tree group
    :return: Iterator of term codes
    """
    d_resolver = project.designation_resolver
    tree_grp = load_concept_tree_group(project, identifier)
    for tree in tree_grp.trees.values():
        # Ensure display values are cached
        d_resolver.prefetch((tree.system, entry.code, tree.version) for entry in tree.entries)
        for entry in tree.entries:
            yield TermCode(
                system=tree.system,
                code=entry.code,
                version=tree.version,
                display=d_resolver.get_display(tree.system, entry.code, tree.version),
            )


def _load_and_contextualize_ui_profiles(
    project: Project,
) -> list[tuple[UIProfile, TermCode, list[str]]]:
    """
    Loads the UI profiles generated in the given project context and associates them with a context and concept tree
    groups that together define the coded identifiers (contextualized term codes) of the underlying criterion.

    :param project: project context
    :return: List of tuples of a UI profile, its context coding, and a list of concept tree group identifiers
    """
    try:
        with (project.output.cohort_selection / "ui" / "ui_profiles.json").open(
            mode="rb"
        ) as fd:
            ui_profiles = UIProfile.List.validate_json(fd.read())
    except OSError as x:
        raise MissingRequirementError(
            f"No UI profiles could be loaded for project {project.name!r}"
        ) from x
    if not ui_profiles:
        raise MissingRequirementError(
            f"No UI profiles found for project {project.name!r}"
        )
    crit_def_map = load_criterion_definitions(project)
    crit_mapping = load_criterion_mapping(project)
    mapping = []
    for uip in ui_profiles:
        mod, name = uip.name.split(".", maxsplit=1)
        mod_crit_defs = crit_def_map[mod]
        crit_def = next(filter(lambda cd: cd.name == name, mod_crit_defs))
        tree_grp_ids = crit_mapping[mod][name][CRITERION_IDENTIFIER_KEY]
        mapping.append((uip, crit_def.context, tree_grp_ids))
    return mapping


class DataBaseError(IOError):
    pass


class DataBaseWriter:
    """
    DataBaseWriter is a class that handles the connection to the database and the insertion of data into the database
    for the feasibility tool ontology.
    """

    def __init__(self, host: str, port: int, database: str, user: str, password: str):
        self.db_connection = None
        last_err = None
        for _ in range(30):
            try:
                self.db_connection = psycopg.connect(
                    host=host,
                    port=port,
                    dbname=database,
                    user=user,
                    password=password,
                )
                break
            except psycopg.OperationalError as x:
                last_err = x
                sleep(1)
        else:
            raise DataBaseError(
                f"Failed to establish a connection to database {database!r} @ {host}:{port}",
                last_err,
            )
        if self.db_connection:
            self.cursor = self.db_connection.cursor()
            self.cursor.execute(_STMT_CREATE_TABLE_TERMCODE)
            self.cursor.execute(_STMT_CREATE_TABLE_CONTEXT)
            self.cursor.execute(_STMT_CREATE_TABLE_UI_PROFILE)
            self.cursor.execute(_STMT_CREATE_TABLE_CONTEXTUALIZED_TERMCODE)
            self.cursor.execute(add_comment_on_context_termcode_hash)
            self.db_connection.commit()

    def close(self):
        """
        Closes the connection to the database
        """
        if self.db_connection is not None:
            self.cursor.close()
            self.db_connection.close()

    def __del__(self):
        self.close()

    @staticmethod
    def for_postgres_container(container: Container) -> "DataBaseWriter":
        """
        Creates an instance of this class connected to a database running in a Postgres Docker container

        :param container: Postgres Docker container running the database server to connect to
        :return: ``DataBaseWriter`` connected to the database in the Docker container
        """
        port = container.attrs["NetworkSettings"]["Ports"]["5432/tcp"][0]["HostPort"]
        env = container.attrs["Config"]["Env"]
        return DataBaseWriter(
            host="localhost",
            port=int(port),
            database=next(
                (e.split("=")[1] for e in env if e.startswith("POSTGRES_DB=")),
                "postgres",
            ),
            user=next(
                (e.split("=")[1] for e in env if e.startswith("POSTGRES_USER=")),
                "postgres",
            ),
            password=next(
                (e.split("=")[1] for e in env if e.startswith("POSTGRES_PASSWORD=")),
                "postgres",
            ),
        )

    def run_script(self, sql_script: str | bytes):
        """
        Runs a SQL script on the database
        """
        self.cursor.execute(sql_script)

    def insert_term_codes(self, term_codes: Iterable[TermCode]):
        """
        Inserts the term codes into the database
        :param term_codes: the term codes to be inserted
        """
        row_gen = ((tc.system, tc.code, tc.version, tc.display) for tc in term_codes)
        self.cursor.executemany(_STMT_INSERT_INTO_TABLE_TERMCODE, row_gen)
        self.db_connection.commit()

    def insert_context_codes(self, context_codes: Iterable[TermCode]):
        """
        Inserts the context codes into the database
        :param context_codes: the context codes to be inserted
        """
        row_gen = ((tc.system, tc.code, tc.version, tc.display) for tc in context_codes)
        self.cursor.executemany(_STMT_INSERT_INTO_TABLE_CONTEXT, row_gen)
        self.db_connection.commit()

    def link_contextualized_term_code_to_ui_profile(
        self, contextualized_term_codes: Iterable[tuple[TermCode, TermCode, str]]
    ):
        """
        Links a list of contextualized term codes to their corresponding ui profiles
        :param contextualized_term_codes: List of tuples each containing a context, a term code, and a UI profile name
        """
        self.cursor.executemany(
            _STMT_INSERT_INTO_TABLE_CONTEXTUALIZED_TERMCODE,
            (
                (
                    _calculate_context_term_code_hash(c, tc),
                    c.system,
                    c.code,
                    c.version,
                    c.display,
                    tc.system,
                    tc.code,
                    tc.version,
                    tc.display,
                    uip,
                )
                for c, tc, uip in contextualized_term_codes
            ),
        )
        self.db_connection.commit()

    def insert_ui_profiles(self, ui_profiles: Iterable[UIProfile]):
        """
        Writes the UI profiles to the database
        :param ui_profiles: List of UI profiles to be written to the database
        """
        # COPY INTO is possible here since UI profiles should be unique
        with self.cursor.copy(_STMT_COPY_INTO_TABLE_UI_PROFILE) as copy:
            copy.set_types(["text", "json"])
            for row in (
                (uip.name, uip.model_dump_json(exclude_none=True))
                for uip in ui_profiles
            ):
                copy.write_row(row)
        self.db_connection.commit()

    def drop_tables(self, table_name: str):
        """
        Drops the table with the given name
        :param table_name: Name of the table to be dropped
        """
        drop_table_command = f"DROP TABLE {table_name};"
        self.cursor.execute(drop_table_command)

    def insert_criteria_set(self, criteria_set: CriteriaSet, project: Project):
        """
        Adds the value set to the database
        :param criteria_set: the criteria set to be added
        :param project: the project serving as the context to resolve the criteria set in
        """
        _logger.debug("Inserting criteria set '%s'", criteria_set.url)
        term_codes = (
            e
            for t_grp in criteria_set.tree_groups
            for e in _iter_concept_tree_group(project, t_grp)
        )
        # TODO: Remove this context once we know the context:
        self.insert_context_codes([criteria_set.context])
        self.insert_term_codes(term_codes)
        self.db_connection.commit()

    def write_and_link_ui_profiles(self, project: Project):
        """
        Writes the UI profiles, their mapping to contextualized term codes, and their criteria sets generated in the
        given project context to the database.

        :param project: Project context
        :return:
        """
        c_ui_profiles = _load_and_contextualize_ui_profiles(project)
        _logger.info("Inserting contexts")
        context_codes = (context_code for (_, context_code, _) in c_ui_profiles)
        self.insert_context_codes(context_codes)
        _logger.info("Inserting term codes")
        tree_grp_ids = {
            g_id for (_, _, tree_grp_ids) in c_ui_profiles for g_id in tree_grp_ids
        }
        for g_id in tree_grp_ids:
            _logger.debug("Inserting term codes of concept tree group '%s'", g_id)
            self.insert_term_codes(_iter_concept_tree_group(project, g_id))
        _logger.info("Inserting UI profiles")
        ui_profiles = (ui_profile for (ui_profile, _, _) in c_ui_profiles)
        self.insert_ui_profiles(ui_profiles)
        # Linking
        _logger.info("Linking contextualized term codes and UI profiles")
        # TODO: Concept tree group files are read a second time. Check if this is significant enough to justify a
        #       different approach. Other approaches would likely hold all data in RAM at once
        for uip, ctxt, tree_grp_ids in c_ui_profiles:
            for tree_grp_id in tree_grp_ids:
                _logger.debug(
                    "Linking UI profile '%s' to concept tree group '%s'",
                    uip.name,
                    tree_grp_id,
                )
                values = (
                    (ctxt, tc, uip.name)
                    for tc in _iter_concept_tree_group(project, tree_grp_id)
                )
                self.link_contextualized_term_code_to_ui_profile(values)
        # Criteria sets
        _logger.info("Inserting criteria sets")
        criteria_sets = (
            cs
            for uip in ui_profiles
            for ad in uip.attributeDefinitions
            for cs in ad.referencedCriteriaSet
            if ad.type == "reference"
        )
        for cs in criteria_sets:
            # TODO: Does insert all criteria sets at once provide a benefit?
            self.insert_criteria_set(cs, project)


@contextmanager
def db_container_writer(docker_container: Container):
    """
    Context manager providing a database writer targeting the given Docker container

    :param docker_container: Docker PostgreSQL container
    """
    writer = DataBaseWriter.for_postgres_container(docker_container)
    try:
        yield writer
    finally:
        writer.close()
