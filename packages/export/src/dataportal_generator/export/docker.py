import os
import time
from contextlib import contextmanager

import docker
from dataportal_generator.common.log.functions import get_logger
from docker.models.containers import Container

_logger = get_logger(__name__)

POSTGRES_IMAGE: str = f"postgres:{os.environ.get('POSTGRES_VERSION', 'latest')}" + (
    f"-{os.environ['POSTGRES_BASE_IMAGE']}"
    if "POSTGRES_BASE_IMAGE" in os.environ
    else ""
)


def await_healthy_container(container: Container, timeout: float = 60.0, interval: float = 1.0):
    """
    Waits for the given container to become healthy. Requires a health check to be defined

    :param container: Docker container to wait for
    :param timeout: Timeout in seconds
    :param interval: Interval in seconds between status checks
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        container.reload()  # attrs are a snapshot (cached), so refresh them every time
        state = container.attrs["State"]
        if state["Status"] in ("exited", "dead"):
            raise RuntimeError(f"Container '{container.name}' stopped while waiting for it to become healthy'")
        health = state.get("Health")
        if health is None:
            raise RuntimeError(f"Container '{container.name}' has no healthcheck defined'")
        if health["Status"] == "healthy":
            return
        time.sleep(interval)
    raise TimeoutError(f"Container '{container.name}' did not become healthy in {timeout}s")


@contextmanager
def docker_container(name: str, image: str, **kwargs):
    """
    Context manager for a Docker Container under the given name using the given image. Handles creation, start up, and
    stopping of the container

    :param name: Name of the container
    :param image: Image to create the container from
    :param kwargs: Key word arguments to pass to ``docker.containers.run()``
    :return: Docker container object
    """
    client = docker.from_env()
    existing_containers = client.containers.list(
        all=True, filters={"name": name}
    )
    for container in existing_containers:
        _logger.debug(
            f"Stopping and removing existing Docker container {container.name!r}"
        )
        container.stop()
        container.remove()
    _kwargs = {"name": name, "detach": True}
    _kwargs.update(kwargs)
    container = client.containers.run(
        image,
        **_kwargs
    )
    _logger.debug(f"Started Docker container {container.name!r}")
    try:
        yield container
    finally:
        _logger.debug(f"Stopping and removing Docker container {container.name!r}")
        container.stop()
        container.remove()


@contextmanager
def postgres_container(name: str, **kwargs):
    """
    Context manager for a PostgreSQL Docker container with given name. Handles creation, start up, and stopping of the
    container

    :param name: Name of the container
    :param kwargs: Key word arguments to pass to ``docker.containers.run()``
    :return: PostgreSQL Docker container object
    """
    _kwargs = {
            "ports": {"5432/tcp": 5432},
            "detach": True,
            "healthcheck": {
                "test": ["CMD-SHELL", "pg_isready"],
                "interval": 5_000_000_000,
                "timeout": 10_000_000_000,
                "retries": 60,
                "start_period": 5_000_000_000
            }
    }
    _kwargs.update(kwargs)
    env = {
        "POSTGRES_DB": "postgres",
        "POSTGRES_USER": "postgres",
        "POSTGRES_PASSWORD": "postgres",
        "PGUSER": "postgres",
    }
    env.update(kwargs.get("environment", {}))
    _kwargs["environment"] = env
    with docker_container(name, POSTGRES_IMAGE, **_kwargs) as c:
        await_healthy_container(c)
        yield c
