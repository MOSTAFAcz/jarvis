from __future__ import annotations

from dataclasses import replace

import pytest

from jarvis.database.database import Database
from jarvis.infra_monitoring import repository as repo
from jarvis.infra_monitoring.bootstrap import bootstrap_targets


@pytest.fixture
def database(settings) -> Database:
    db = Database(settings.db_path)
    db.initialize()
    return db


def test_bootstrap_creates_host_service_and_network_targets(settings, database: Database) -> None:
    configured = replace(
        settings,
        infra_monitoring_services="jarvis.service,nginx.service",
        infra_monitoring_network_targets="tcp:192.168.1.1:443,dns:example.com,icmp:1.1.1.1",
    )
    created = bootstrap_targets(database, configured)
    names = {t.name for t in created}
    assert "local-host" in names
    assert "service:jarvis.service" in names
    assert "service:nginx.service" in names
    assert "tcp:192.168.1.1:443" in names
    assert "dns:example.com" in names
    assert "icmp:1.1.1.1" in names
    _, total = repo.list_targets(database)
    assert total == 6


def test_bootstrap_is_idempotent(settings, database: Database) -> None:
    configured = replace(
        settings,
        infra_monitoring_services="jarvis.service",
        infra_monitoring_network_targets="tcp:1.1.1.1:53",
    )
    bootstrap_targets(database, configured)
    bootstrap_targets(database, configured)
    targets, total = repo.list_targets(database)
    assert total == 3
    assert sorted(t.name for t in targets) == ["local-host", "service:jarvis.service", "tcp:1.1.1.1:53"] # noqa: E501


def test_bootstrap_rejects_invalid_specs(settings, database: Database) -> None:
    bad = replace(settings, infra_monitoring_network_targets="tcp:169.254.169.254:80")
    with pytest.raises(ValueError):
        bootstrap_targets(database, bad)
    bad_service = replace(settings, infra_monitoring_services="bad unit name")
    with pytest.raises(ValueError):
        bootstrap_targets(database, bad_service)
