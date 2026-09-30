"""RabbitMQ connection settings shared by WorkerXY communication services."""

import os
from urllib.parse import quote

import creds


def connection_url() -> str:
    """Return an explicit URL or build one from environment/legacy settings."""
    configured_url = os.getenv("RABBITMQ_URL")
    if configured_url:
        return configured_url

    username = os.getenv("RABBITMQ_USER", creds.RABBITMQUSER)
    password = os.getenv("RABBITMQ_PASSWORD", creds.RABBITMQ_PASSWORD)
    host = os.getenv("RABBITMQ_HOST", "localhost")
    port = os.getenv("RABBITMQ_PORT", "5672")
    return f"amqp://{quote(username, safe='')}:{quote(password, safe='')}@{host}:{port}/"
