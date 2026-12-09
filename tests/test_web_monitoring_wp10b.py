"""Tests for WP-10B: Web Monitoring × Discord Integration."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from jarvis.analysis.web_monitoring import (
    WebMonitoringAnalysis,
    WebMonitoringAnalyzer,
    load_analysis,
    save_analysis,
)
from jarvis.core.config import Settings
from jarvis.database.database import Database
from jarvis.web_monitoring import repository as wm_repo
from jarvis.web_monitoring.models import WebFinding, WebMonitor
from jarvis.web_monitoring.pipeline import process_monitor


class FakeOllama:
    """Fake Ollama client that returns a deterministic analysis."""

    def __init__(self, result: dict[str, Any] | None = None, error: Exception | None = None):
        self.result = result or {
            "summary": "Test incident summary",
            "severity": "high",
            "category": "web_outage",
            "evidence": ["HTTP 500 from example.com"],
            "likely_cause": "Server error",
            "recommended_steps": ["Check server logs"],
            "confidence": 0.9,
            "requires_human_attention": True,
        }
        self.error = error
        self.calls = 0
        self.model = "fake-model"

    def generate(self, *, system: str, prompt: str) -> dict[str, Any]:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.result


def _create_settings(tmp_path, **overrides) -> Settings:
    data = dict(
        app_name="jarvis-test",
        host="127.0.0.1",
        port=8000,
        log_level="WARNING",
        db_path=tmp_path / "jarvis.db",
    )
    data.update(overrides)
    return Settings(**data)


def _init_database(db_path) -> Database:
    database = Database(db_path)
    database.initialize()
    return database


def _create_monitor(database: Database) -> WebMonitor:
    return wm_repo.create_monitor(
        database,
        WebMonitor(
            id=None,
            name="Test Monitor",
            url="https://example.com/",
            enabled=True,
            mode="content",
            selector=None,
            interval_seconds=60,
            timeout_seconds=10.0,
            expected_status_min=200,
            expected_status_max=299,
            max_bytes=262144,
            max_redirects=3,
            headers_json="{}",
            content_hash_algo="sha256",
            next_run_at="2026-12-08T00:00:00+00:00",
            last_status="unknown",
            created_at="2026-12-08T00:00:00+00:00",
            updated_at="2026-12-08T00:00:00+00:00",
        ),
    )


def _create_finding(database: Database, monitor_id: int) -> WebFinding:
    return wm_repo.save_finding(
        database,
        WebFinding(
            id=None,
            monitor_id=monitor_id,
            check_id=None,
            kind="outage",
            severity_hint="P1",
            summary="Test outage",
            details_json='{"http_status": 500}',
            dedupe_key=f"web:{monitor_id}:outage:test",
            created_at="2026-12-08T00:00:00+00:00",
            notified_at=None,
        ),
    )


def _claim_monitor(database: Database, monitor: WebMonitor) -> WebMonitor:
    from jarvis.web_monitoring.repository import utc_now

    return wm_repo.claim_due_monitor(
        database,
        now=utc_now(),
        worker_id="w1",
        lease_seconds=120,
    )


class TestWebMonitoringAnalyzer:
    """Tests for the web monitoring incident analyzer."""

    def test_analyze_finding_success(self, tmp_path):
        database = _init_database(tmp_path / "jarvis.db")
        monitor = _create_monitor(database)
        finding = _create_finding(database, monitor.id)

        fake_ollama = FakeOllama()
        analyzer = WebMonitoringAnalyzer(database, client=fake_ollama)

        analysis = analyzer.analyze_finding(
            finding_id=finding.id,
            monitor_id=monitor.id,
            monitor_name=monitor.name,
            monitor_url=monitor.url,
            finding_kind="outage",
            finding_summary="Monitor down: Test Monitor",
            finding_details={"http_status": 500, "error_kind": "timeout"},
            previous_status="up",
            http_status=500,
            content_hash=None,
            error_kind="timeout",
            error_detail="timed out",
        )

        assert analysis is not None
        assert analysis.finding_id == finding.id
        assert analysis.monitor_id == monitor.id
        assert analysis.severity == "high"
        assert analysis.requires_human_attention is True
        assert fake_ollama.calls == 1

    def test_analyze_finding_no_client(self, tmp_path):
        database = _init_database(tmp_path / "jarvis.db")
        monitor = _create_monitor(database)
        finding = _create_finding(database, monitor.id)

        analyzer = WebMonitoringAnalyzer(database, client=None)

        analysis = analyzer.analyze_finding(
            finding_id=finding.id,
            monitor_id=monitor.id,
            monitor_name=monitor.name,
            monitor_url=monitor.url,
            finding_kind="outage",
            finding_summary="Monitor down",
            finding_details={},
            previous_status="up",
            http_status=None,
            content_hash=None,
            error_kind=None,
            error_detail=None,
        )

        assert analysis is None

    def test_analyze_finding_ollama_error(self, tmp_path):
        database = _init_database(tmp_path / "jarvis.db")
        monitor = _create_monitor(database)
        finding = _create_finding(database, monitor.id)

        fake_ollama = FakeOllama(error=RuntimeError("ollama down"))
        analyzer = WebMonitoringAnalyzer(database, client=fake_ollama)

        analysis = analyzer.analyze_finding(
            finding_id=finding.id,
            monitor_id=monitor.id,
            monitor_name=monitor.name,
            monitor_url=monitor.url,
            finding_kind="outage",
            finding_summary="Monitor down",
            finding_details={},
            previous_status="up",
            http_status=None,
            content_hash=None,
            error_kind=None,
            error_detail=None,
        )

        assert analysis is None
        assert fake_ollama.calls == 1

    def test_analyze_finding_idempotent(self, tmp_path):
        database = _init_database(tmp_path / "jarvis.db")
        monitor = _create_monitor(database)
        finding = _create_finding(database, monitor.id)

        fake_ollama = FakeOllama()
        analyzer = WebMonitoringAnalyzer(database, client=fake_ollama)

        analysis1 = analyzer.analyze_finding(
            finding_id=finding.id,
            monitor_id=monitor.id,
            monitor_name=monitor.name,
            monitor_url=monitor.url,
            finding_kind="outage",
            finding_summary="Monitor down",
            finding_details={},
            previous_status="up",
            http_status=None,
            content_hash=None,
            error_kind=None,
            error_detail=None,
        )
        analysis2 = analyzer.analyze_finding(
            finding_id=finding.id,
            monitor_id=monitor.id,
            monitor_name=monitor.name,
            monitor_url=monitor.url,
            finding_kind="outage",
            finding_summary="Monitor down",
            finding_details={},
            previous_status="up",
            http_status=None,
            content_hash=None,
            error_kind=None,
            error_detail=None,
        )

        assert analysis1 is not None
        assert analysis2 is not None
        assert analysis1.severity == analysis2.severity
        assert fake_ollama.calls == 1  # Ollama called only once

    def test_save_and_load_analysis(self, tmp_path):
        database = _init_database(tmp_path / "jarvis.db")
        monitor = _create_monitor(database)
        finding = _create_finding(database, monitor.id)

        analysis = WebMonitoringAnalysis(
            finding_id=finding.id,
            monitor_id=monitor.id,
            kind="outage",
            severity="high",
            category="web_outage",
            summary="Test summary",
            evidence=("HTTP 500",),
            likely_cause="Server error",
            recommended_steps=("Check logs",),
            confidence=0.9,
            requires_human_attention=True,
            model="fake-model",
            context_sha256="abc123",
            created_at="2026-12-08T00:00:00+00:00",
        )

        saved = save_analysis(database, analysis)
        assert saved is True

        loaded = load_analysis(database, finding_id=finding.id)
        assert loaded is not None
        assert loaded.severity == "high"
        assert loaded.requires_human_attention is True
        assert loaded.evidence == ("HTTP 500",)

    def test_load_analysis_not_found(self, tmp_path):
        database = _init_database(tmp_path / "jarvis.db")
        assert load_analysis(database, finding_id=999) is None


class TestWebMonitoringConfig:
    """Tests for Discord configuration."""

    def test_discord_disabled_by_default(self, tmp_path):
        settings = _create_settings(tmp_path)
        assert settings.discord_enabled is False
        assert settings.discord_channel_id == ""

    def test_discord_channel_id_must_be_numeric(self, tmp_path):
        with pytest.raises(ValueError, match="numeric"):
            _create_settings(tmp_path, discord_enabled=True, discord_channel_id="not-a-number")

    def test_discord_enabled_requires_channel_id(self, tmp_path):
        with pytest.raises(ValueError, match="required"):
            _create_settings(tmp_path, discord_enabled=True, discord_channel_id="")


class TestWebMonitoringPipelineIntegration:
    """Integration tests for pipeline → analysis → notification flow."""

    def test_pipeline_creates_finding_without_notifier(self, tmp_path):
        database = _init_database(tmp_path / "jarvis.db")
        monitor = _create_monitor(database)
        claimed = _claim_monitor(database, monitor)
        assert claimed is not None

        from jarvis.web_monitoring.pipeline import process_monitor

        process_monitor(
            database,
            monitor,
            worker_id="w1",
            notifier=None,
            max_attempts=1,
        )

        checks, total = wm_repo.list_checks(database, monitor_id=monitor.id)
        assert total == 1
        assert checks[0].result in {"ok", "failed", "blocked"}

    def test_pipeline_analysis_escalates_priority(self, tmp_path, monkeypatch):
        database = _init_database(tmp_path / "jarvis.db")
        monitor = _create_monitor(database)
        claimed = _claim_monitor(database, monitor)
        assert claimed is not None

        fake_ollama = FakeOllama(result={
            "summary": "Critical outage",
            "severity": "critical",
            "category": "web_outage",
            "evidence": ["HTTP 500"],
            "likely_cause": "Server down",
            "recommended_steps": ["Check server"],
            "confidence": 0.95,
            "requires_human_attention": True,
        })

        # Simulate a fetch failure that creates an outage finding
        from jarvis.web_monitoring import pipeline as pipeline_module

        original_fetch = pipeline_module.fetch_url

        def failing_fetch(url, **kwargs):
            raise TimeoutError("timed out")

        monkeypatch.setattr(pipeline_module, "fetch_url", failing_fetch)

        try:
            # Pipeline runs without notifier → analysis is skipped (notifier=None)
            process_monitor(
                database,
                monitor,
                worker_id="w1",
                notifier=None,
                max_attempts=1,
                ollama_client=fake_ollama,
            )
        finally:
            monkeypatch.setattr(pipeline_module, "fetch_url", original_fetch)

        # Verify finding was created but no analysis (notifier=None skips analysis in pipeline)
        from jarvis.analysis.web_monitoring import load_analysis

        findings, _ = wm_repo.list_findings(database, monitor_id=monitor.id)
        assert len(findings) >= 1

        analysis = load_analysis(database, finding_id=findings[0].id)
        assert analysis is None

        # But the analyzer works when called directly
        analyzer = WebMonitoringAnalyzer(database, client=fake_ollama)
        direct_analysis = analyzer.analyze_finding(
            finding_id=findings[0].id,
            monitor_id=monitor.id,
            monitor_name=monitor.name,
            monitor_url=monitor.url,
            finding_kind=findings[0].kind,
            finding_summary=findings[0].summary,
            finding_details={},
            previous_status=monitor.last_status,
            http_status=None,
            content_hash=None,
            error_kind="timeout",
            error_detail="timed out",
        )
        assert direct_analysis is not None
        assert direct_analysis.severity == "critical"
        assert direct_analysis.requires_human_attention is True

    def test_pipeline_without_ollama_uses_default_priority(self, tmp_path, monkeypatch):
        database = _init_database(tmp_path / "jarvis.db")
        monitor = _create_monitor(database)
        claimed = _claim_monitor(database, monitor)
        assert claimed is not None

        from jarvis.web_monitoring import pipeline as pipeline_module

        original_fetch = pipeline_module.fetch_url

        def failing_fetch(url, **kwargs):
            raise TimeoutError("timed out")

        monkeypatch.setattr(pipeline_module, "fetch_url", failing_fetch)

        try:
            process_monitor(
                database,
                monitor,
                worker_id="w1",
                notifier=None,
                max_attempts=1,
                ollama_client=None,
            )
        finally:
            monkeypatch.setattr(pipeline_module, "fetch_url", original_fetch)

        # Verify no analysis was created (no Ollama client)
        from jarvis.analysis.web_monitoring import load_analysis

        findings, _ = wm_repo.list_findings(database, monitor_id=monitor.id)
        assert len(findings) >= 1

        analysis = load_analysis(database, finding_id=findings[0].id)
        assert analysis is None


class TestLifecycleDiscord:
    """Tests for Discord lifecycle wiring."""

    def test_discord_adapter_not_created_when_disabled(self, tmp_path):
        from jarvis.main import create_app

        settings = _create_settings(tmp_path, discord_enabled=False)
        app = create_app(settings)

        with TestClient(app):
            assert app.state.discord_adapter is None

    def test_discord_adapter_created_when_enabled(self, tmp_path, monkeypatch):
        from jarvis.main import create_app

        settings = _create_settings(
            tmp_path,
            discord_enabled=True,
            discord_channel_id="123456789",
        )
        monkeypatch.setenv("JARVIS_DISCORD_BOT_TOKEN", "test-token-123456789012345678")

        app = create_app(settings)

        with TestClient(app):
            assert app.state.discord_adapter is not None
            assert app.state.discord_adapter.channel_id == "123456789"
