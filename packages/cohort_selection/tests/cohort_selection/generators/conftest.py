import http.client
import logging
from pathlib import Path

import pytest
from pytest_docker import Services

_logger = logging.getLogger(__name__)


_RESOURCES = Path(__file__).parent / "resources"


@pytest.fixture(scope="session")
def docker_compose_file() -> str:
    return str(Path(__file__).parent / "compose.yaml")


@pytest.fixture(scope="session")
def docker_compose_project_name() -> str:
    return "test-" + __name__.replace(".", "-")


@pytest.fixture(scope="session")
def docker_setup() -> list[str]:
    return ["down -v", "up -d --wait"]


def _upload_terminology_bundle(host: str, port: int):
    data = _RESOURCES.joinpath("terminologies.json").read_bytes()
    conn = http.client.HTTPConnection(host, port)
    conn.request("POST", "/fhir", data, {"Content-Type": "application/json"})
    response = conn.getresponse()
    if response.status == 200:
        _logger.debug("Successfully uploaded terminology data")
    else:
        raise Exception(f"Failed to upload terminology data. Reason: {response.msg}")


@pytest.fixture(scope="session")
def terminology_server(docker_services: Services) -> str:
    host_port = docker_services.port_for("terminology-server", 8080)
    _upload_terminology_bundle("localhost", host_port)
    return f"http://localhost:{host_port}/fhir"
