import functools
import logging.config
import os
import sys
from pathlib import Path

from dataportal_generator.common.log import DEFAULT_LOGGING_CONFIG_FILE

_logger = None


@functools.cache
def configure_logging(project_dir: Path):
    # Process logging.yaml file and set logging config after
    logging_config_file = project_dir / "logging.yaml"
    if not logging_config_file.exists():
        logging_config_file = DEFAULT_LOGGING_CONFIG_FILE

    with open(logging_config_file, mode="rb") as config_f:
        import yaml

        config = yaml.load(config_f, Loader=yaml.Loader)

    logging_dir = project_dir / "logs"
    logging_dir.mkdir(parents=True, exist_ok=True)

    for name, handler in config["handlers"].items():
        if handler.get("class") == "logging.FileHandler":
            file_name = handler["filename"]
            script_name = os.path.splitext(os.path.basename(sys.argv[0]))[0]
            handler["filename"] = str(
                logging_dir.joinpath(
                    file_name.format(log_file_name=script_name + ".log")
                ).resolve()
            )
    logging.config.dictConfig(config)

    global _logger
    _logger = logging.getLogger(__name__)
    _logger.info(
        f"Logging using configuration options defined @ {logging_config_file!r}"
    )


def get_logger(name: str | None = None) -> logging.LoggerAdapter:
    """
    Returns a logger while also initializing project log if not done already
    :param name: Name of the logger
    :return: `logging.LoggerAdapter` instance to log with
    """
    return logging.LoggerAdapter(logging.getLogger(name))
