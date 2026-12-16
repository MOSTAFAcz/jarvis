"""Targeted WP-15 AI extension tests."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from jarvis.analysis.context import (
    _MAX_CONTEXT_CHARS,
    SYSTEM_PROMPT,
    build_incident_context,
)
from jarvis.analysis.models import (
    AnalysisValidationError,
    parse_extended_analysis,
)
from jarvis.analysis.ollama import (
    OllamaClient,
    OllamaMaxRetriesError,
    OllamaResponseError,
    OllamaTimeoutError,
    OllamaUnavailableError,
)
from jarvis.analysis.repository import (
    IncidentAnalysis,
    RecommendationRecord,
    analysis_count,
    load_analysis,
    load_recommendations,
    save_analysis,
    save_recommendations,
)
from jarvis.analysis.service import IncidentAnalyzer, _build_historical_context
from jarvis.database.database import Database
from jarvis.database.migrator import current_version, migrate

REAL_MIGRATIONS = Path(__file__).resolve().parents[1] / "src/jarvis/database/migrations"

VALID_ANALYSIS: dict[str, Any] = {
    "summary": "Workflow failed after a dependency update",
    "severity": "high",
    "category": "workflow_failure",
    "evidence": ["workflow_run status=failure", "head_sha=abcdef1234567890"],
    "likely_cause": "A dependency change likely broke the test job",
    "recommended_steps": ["Inspect the failed workflow log", "Review the changed dependency"],
    "confidence": 0.72,
    "requires_human_attention": True,
}

VALID_EXTENDED: dict[str, Any] = {
    "summary": "Workflow failed after dependency update",
    "severity": "high",
    "category": "workflow_failure",
    "evidence": ["workflow_run conclusion=failure"],
    "likely_cause": "Dependency change broke CI",
    "recommendations": [
        {
            "action": "Inspect failed workflow logs",
            "action_type": "investigate",
            "reasoning": "Logs confirm failing step",
            "confidence": 0.9,
            "missing_info": None,
            "requires_human": True,
        },
        {
            "action": "Monitor next run",
            "action_type": "monitor",
            "reasoning": "Need confirmation after fix",
            "confidence": 0.6,
            "missing_info": "rerun result",
            "requires_human": False,
        },
    ],
    "confidence": 0.8,
    "requires_human_attention": True,
    "historical_context_used": True,
}


class FakeResponse:
    def __init__(self, raw: bytes) -> None:
        self.raw = raw

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self, size: int = -1) -> bytes:
        return self.raw if size < 0 else self.raw[:size]


class FakeOpener:
    def __init__(
        self,
        *,
        raw: bytes | None = None,
        error: Exception | None = None,
        errors: list[Exception] | None = None,
    ) -> None:
        self.raw = raw
        self.error = error
        self.errors = list(errors or [])
        self.calls = 0
        self.timeout: float | None = None

    def open(self, request: Any, timeout: float | None = None) -> FakeResponse:
        self.calls += 1
        self.timeout = timeout
        if self.errors:
            err = self.errors.pop(0)
            raise err
        if self.error is not None:
            raise self.error
        assert self.raw is not None
        return FakeResponse(self.raw)


class SequenceOllama:
    def __init__(self, responses: list[object], *, model: str = "fake-model") -> None:
        self.model = model
        self.responses = list(responses)
        self.calls = 0
        self.prompts: list[str] = []
        self.systems: list[str] = []

    def generate(self, *, system: str, prompt: str) -> object:
        self.calls += 1
        self.prompts.append(prompt)
        self.systems.append(system)
        resp = self.responses.pop(0)
        if isinstance(resp, Exception):
            raise resp
        return resp


def _envelope(analysis: dict[str, Any]) -> bytes:
    return json.dumps({"response": json.dumps(analysis)}).encode("utf-8")


def _make_analysis(
    delivery_id: str,
    *,
    event: str = "workflow_run",
    repo: str | None = "o/r",
    category: str = "workflow_failure",
    summary: str = "s",
    created_at: str = "2026-01-01T00:00:00+00:00",
) -> IncidentAnalysis:
    return IncidentAnalysis(
        delivery_id=delivery_id,
        event=event,
        repository=repo,
        summary=summary,
        severity="high",
        category=category,
        evidence=("e1",),
        likely_cause="cause",
        recommended_steps=("step1",),
        confidence=0.7,
        requires_human_attention=True,
        model="fake",
        context_sha256="x" * 64,
        created_at=created_at,
    )


def _copy_migrations(destination: Path, migrations_dir: Path, max_version: int) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    for file in migrations_dir.glob("*.sql"):
        prefix = file.name.split("_", 1)[0]
        if prefix.isdigit() and int(prefix) <= max_version:
            (destination / file.name).write_text(
                file.read_text(encoding="utf-8"), encoding="utf-8"
            )


def _seed_legacy_data(connection: sqlite3.Connection) -> None:
    connection.execute(
        "INSERT OR IGNORE INTO github_events "
        "(delivery_id,event,action,repository,installation_id,payload,received_at) "
        "VALUES ('d1','workflow_run','completed','o/r',NULL,'{}',"
        "'2026-01-01T00:00:00+00:00')"
    )
    connection.execute(
        "INSERT INTO github_incident_analyses ("
        "delivery_id,event,repository,summary,severity,category,evidence_json,"
        "likely_cause,recommended_steps_json,confidence,requires_human_attention,"
        "model,context_sha256,created_at"
        ") VALUES ("
        "'d1','workflow_run','o/r','sum','high','workflow_failure',"
        "'[\"e\"]','cause','[\"s\"]',0.7,1,'m','h','2026-01-01T00:00:00+00:00')"
    )
    connection.execute(
        "INSERT INTO github_audit(delivery_id,event,outcome,detail,created_at) "
        "VALUES ('d1','workflow_run','analysis_saved','ok','2026-01-01T00:00:00+00:00')"
    )
    connection.commit()


def _create_v12_db(path: Path, tmp_path: Path) -> Path:
    migrations = tmp_path / "migrations-001-012"
    _copy_migrations(migrations, REAL_MIGRATIONS, 12)
    connection = sqlite3.connect(path)
    try:
        migrate(connection, migrations)
        _seed_legacy_data(connection)
    finally:
        connection.close()
    return path


def _assert_legacy_data_preserved(connection: sqlite3.Connection) -> None:
    row = connection.execute(
        "SELECT delivery_id, summary, severity, category "
        "FROM github_incident_analyses WHERE delivery_id='d1'"
    ).fetchone()
    assert tuple(row) == ("d1", "sum", "high", "workflow_failure")
    assert connection.execute("SELECT COUNT(*) FROM github_audit").fetchone()[0] == 1


def test_migration_chain_is_continuous_001_through_013() -> None:
    versions = sorted(
        int(file.name.split("_", 1)[0])
        for file in REAL_MIGRATIONS.glob("*.sql")
        if file.name.split("_", 1)[0].isdigit()
    )
    assert versions == list(range(1, 14))
    names = {file.name for file in REAL_MIGRATIONS.glob("*.sql")}
    assert "008_ai_extension.sql" not in names
    assert "013_ai_extension.sql" in names


def test_migration_013_creates_tables_indexes_and_is_idempotent(tmp_path: Path) -> None:
    db = Database(tmp_path / "j.db")
    db.initialize()
    with db.connection() as conn:
        assert current_version(conn) == 13
        phase = conn.execute("SELECT value FROM app_meta WHERE key='schema_phase'").fetchone()[0]
        assert phase == "13"
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        assert {"ai_recurring_patterns", "ai_trend_snapshots", "ai_recommendations"} <= tables
        indexes = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND name IS NOT NULL"
            ).fetchall()
        }
        assert {
            "idx_incident_analyses_repository_created",
            "idx_incident_analyses_category_created",
            "idx_incident_analyses_event_created",
            "idx_ai_recurring_patterns_repo_event",
            "idx_ai_recurring_patterns_category",
            "idx_ai_trend_snapshots_repo_period",
            "idx_ai_trend_snapshots_period",
            "idx_ai_recommendations_analysis",
        } <= indexes
        migrate(conn, REAL_MIGRATIONS)
        assert current_version(conn) == 13
        assert (
            conn.execute("SELECT value FROM app_meta WHERE key='schema_phase'").fetchone()[0]
            == "13"
        )


def test_migration_013_upgrades_v12_db_and_preserves_existing_data(tmp_path: Path) -> None:
    db_path = _create_v12_db(tmp_path / "v12.db", tmp_path)
    db = Database(db_path)
    db.initialize()
    with db.connection() as conn:
        assert current_version(conn) == 13
        phase = conn.execute("SELECT value FROM app_meta WHERE key='schema_phase'").fetchone()[0]
        assert phase == "13"
        _assert_legacy_data_preserved(conn)
        assert conn.execute("SELECT COUNT(*) FROM ai_recurring_patterns").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM ai_trend_snapshots").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM ai_recommendations").fetchone()[0] == 0


def test_migration_013_failure_rolls_back_and_retry_succeeds(tmp_path: Path) -> None:
    db_path = tmp_path / "base.db"
    mig_dir = tmp_path / "migs"
    _copy_migrations(mig_dir, REAL_MIGRATIONS, 12)
    conn = sqlite3.connect(db_path)
    try:
        migrate(conn, mig_dir)
        _seed_legacy_data(conn)
        assert current_version(conn) == 12
    finally:
        conn.close()

    bad = mig_dir / "013_ai_extension.sql"
    bad.write_text(
        (REAL_MIGRATIONS / "013_ai_extension.sql").read_text(encoding="utf-8")
        + "\nTHIS IS NOT SQL;\n",
        encoding="utf-8",
    )
    conn = sqlite3.connect(db_path)
    try:
        with pytest.raises(sqlite3.OperationalError):
            migrate(conn, mig_dir)
        assert current_version(conn) == 12
        phase = conn.execute("SELECT value FROM app_meta WHERE key='schema_phase'").fetchone()[0]
        assert phase == "12"
        _assert_legacy_data_preserved(conn)
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert "ai_recurring_patterns" not in tables
        assert "ai_recommendations" not in tables
    finally:
        conn.close()

    bad.write_text(
        (REAL_MIGRATIONS / "013_ai_extension.sql").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    conn = sqlite3.connect(db_path)
    try:
        migrate(conn, mig_dir)
        assert current_version(conn) == 13
        phase = conn.execute("SELECT value FROM app_meta WHERE key='schema_phase'").fetchone()[0]
        assert phase == "13"
        _assert_legacy_data_preserved(conn)
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert "ai_recurring_patterns" in tables
        assert "ai_recommendations" in tables
    finally:
        conn.close()


# 2) Historical context


def _seed_event(
    db: Database, delivery_id: str, *, event: str = "workflow_run", repo: str | None = "o/r"
) -> None:
    with db.connection() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO github_events "
            "(delivery_id,event,action,repository,installation_id,payload,received_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (delivery_id, event, None, repo, None, "{}", "2026-01-01T00:00:00+00:00"),
        )
        conn.commit()


def test_historical_context_selects_relevant_and_limits_size(tmp_path: Path) -> None:
    db = Database(tmp_path / "j.db")
    db.initialize()
    # same repo/event (most relevant)
    for i in range(6):
        did = f"r{i}"
        _seed_event(db, did, repo="o/r", event="workflow_run")
        save_analysis(
            db,
            _make_analysis(
                did,
                repo="o/r",
                event="workflow_run",
                category="workflow_failure",
                summary=f"same-{i}",
                created_at=f"2026-01-0{i + 1}T00:00:00+00:00",
            ),
        )
    # same event different repo
    _seed_event(db, "e1", repo="other/x", event="workflow_run")
    save_analysis(
        db,
        _make_analysis(
            "e1",
            repo="other/x",
            event="workflow_run",
            category="workflow_failure",
            summary="event-match",
        ),
    )
    # same category different event
    _seed_event(db, "c1", repo="other/x", event="push")
    save_analysis(
        db,
        _make_analysis(
            "c1", repo="other/x", event="push", category="workflow_failure", summary="cat-match"
        ),
    )
    # irrelevant
    _seed_event(db, "x1", repo="z/z", event="issues")
    save_analysis(
        db, _make_analysis("x1", repo="z/z", event="issues", category="issue", summary="irrelevant")
    )

    selected = _build_historical_context(
        db, repository="o/r", event="workflow_run", category="workflow_failure"
    )
    assert 1 <= len(selected) <= 5
    ids = [s["delivery_id"] for s in selected]
    assert len(ids) == len(set(ids))
    # most recent same-repo/event should be present
    assert "r5" in ids
    # irrelevant should not be selected when enough relevant exist
    assert "x1" not in ids


def test_historical_context_empty_and_incomplete_history(tmp_path: Path) -> None:
    db = Database(tmp_path / "j.db")
    db.initialize()
    # empty
    assert (
        _build_historical_context(
            db, repository="o/r", event="workflow_run", category="workflow_failure"
        )
        == []
    )

    # incomplete history: missing optional repository
    _seed_event(db, "bad1", repo=None, event="workflow_run")
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO github_incident_analyses ("
            "delivery_id,event,repository,summary,severity,category,evidence_json,"
            "likely_cause,recommended_steps_json,confidence,requires_human_attention,"
            "model,context_sha256,created_at"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "bad1",
                "workflow_run",
                None,
                "s",
                "high",
                "workflow_failure",
                '["e"]',
                "c",
                '["r"]',
                0.5,
                1,
                "m",
                "h",
                "2026-01-01T00:00:00+00:00",
            ),
        )
        conn.commit()

    selected = _build_historical_context(
        db, repository=None, event="workflow_run", category="workflow_failure"
    )
    assert len(selected) == 1
    assert selected[0]["delivery_id"] == "bad1"
    assert selected[0]["repository"] is None

    # context builder must tolerate missing keys
    context = build_incident_context(
        delivery_id="d",
        event="workflow_run",
        action=None,
        repository="o/r",
        context={},
        payload={},
        historical_analyses=[{"delivery_id": "x"}, {"summary": "y"}],
    )
    assert "historical_context" in context
    assert len(context) <= _MAX_CONTEXT_CHARS


def test_historical_context_malformed_record_is_not_silently_used_as_valid_analysis(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "j.db")
    db.initialize()
    _seed_event(db, "corrupt", repo="o/r", event="workflow_run")
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO github_incident_analyses ("
            "delivery_id,event,repository,summary,severity,category,evidence_json,"
            "likely_cause,recommended_steps_json,confidence,requires_human_attention,"
            "model,context_sha256,created_at"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "corrupt",
                "workflow_run",
                "o/r",
                "s",
                "high",
                "workflow_failure",
                "not-json",
                "c",
                '["r"]',
                0.5,
                1,
                "m",
                "h",
                "2026-01-01T00:00:00+00:00",
            ),
        )
        conn.commit()
    with pytest.raises(ValueError):
        load_analysis(db, "corrupt")

    # malformed rows should also not poison historical selection context building
    bad_history = [{"delivery_id": "", "event": object(), "confidence": "not-a-number"}]
    ctx = build_incident_context(
        delivery_id="d2",
        event="workflow_run",
        action=None,
        repository="o/r",
        context={},
        payload={},
        historical_analyses=bad_history,
    )
    assert '"delivery_id":"d2"' in ctx


# 3) Recommendations


def _rec(delivery_id: str, order: int, action: str = "Inspect logs") -> RecommendationRecord:
    return RecommendationRecord(
        id=0,
        analysis_delivery_id=delivery_id,
        step_order=order,
        action=action,
        action_type="investigate",
        reasoning="because",
        confidence=0.8,
        missing_info=None,
        requires_human=True,
        created_at="2026-01-01T00:00:00+00:00",
    )


def test_recommendations_structured_persistence_and_duplicate_prevention(tmp_path: Path) -> None:
    db = Database(tmp_path / "j.db")
    db.initialize()
    _seed_event(db, "d1")
    save_analysis(db, _make_analysis("d1"))
    save_recommendations(db, "d1", [_rec("d1", 1, "a1"), _rec("d1", 2, "a2")])
    save_recommendations(db, "d1", [_rec("d1", 1, "new")])  # replace, no duplicates

    rows = load_recommendations(db, "d1")
    assert [r.step_order for r in rows] == [1]
    assert rows[0].action == "new"
    assert rows[0].action_type == "investigate"
    assert rows[0].requires_human is True
    assert rows[0].confidence == 0.8


def test_recommendation_malformed_output_confidence_and_evidence_handling() -> None:
    parsed = parse_extended_analysis(VALID_EXTENDED)
    assert parsed.recommendations[0].confidence == 0.9
    assert parsed.evidence == ("workflow_run conclusion=failure",)
    assert parsed.historical_context_used is True

    bad = dict(VALID_EXTENDED)
    bad["recommendations"] = [{"action": "x"}]  # missing fields
    with pytest.raises(AnalysisValidationError):
        parse_extended_analysis(bad)

    bad2 = dict(VALID_EXTENDED)
    bad2["recommendations"] = [dict(VALID_EXTENDED["recommendations"][0], confidence=1.5)]
    with pytest.raises(AnalysisValidationError):
        parse_extended_analysis(bad2)

    bad3 = dict(VALID_EXTENDED)
    bad3["evidence"] = "nope"
    with pytest.raises(AnalysisValidationError):
        parse_extended_analysis(bad3)


def test_recommendation_persistence_failure_does_not_break_saved_analysis(tmp_path: Path) -> None:
    db = Database(tmp_path / "j.db")
    db.initialize()
    _seed_event(db, "d1")
    save_analysis(db, _make_analysis("d1"))
    # FK failure: recommendations reference missing analysis delivery_id
    with pytest.raises(sqlite3.IntegrityError):
        save_recommendations(db, "missing", [_rec("missing", 1)])

    # existing analysis remains intact
    loaded = load_analysis(db, "d1")
    assert loaded is not None
    assert analysis_count(db) == 1

    # service-level: recommendation save failure is logged but analysis is stored
    _seed_event(db, "d2")
    client = SequenceOllama([dict(VALID_EXTENDED)])
    analyzer = IncidentAnalyzer(db, client)
    # force failure by dropping table after analysis save path will try to write
    with db.connection() as conn:
        conn.execute("DROP TABLE ai_recommendations")
        conn.commit()
    result = analyzer.analyze(
        delivery_id="d2",
        event="workflow_run",
        action="completed",
        repository="o/r",
        context={"issue": {"number": 1}},
        payload={"workflow_run": {"conclusion": "failure"}},
    )
    assert result.delivery_id == "d2"
    assert load_analysis(db, "d2") is not None


# 4) Ollama


def test_ollama_timeout_and_bounded_retry_exhaustion() -> None:
    timeout_client = OllamaClient(
        base_url="http://127.0.0.1:11434",
        model="local-model",
        max_retries=0,
        opener=FakeOpener(error=TimeoutError()),
    )
    with pytest.raises(OllamaTimeoutError):
        timeout_client.generate(system=SYSTEM_PROMPT, prompt="p")

    retry_client = OllamaClient(
        base_url="http://127.0.0.1:11434",
        model="local-model",
        max_retries=2,
        base_retry_delay_seconds=0,
        opener=FakeOpener(errors=[TimeoutError(), TimeoutError(), TimeoutError()]),
    )
    with pytest.raises(OllamaMaxRetriesError) as err:
        retry_client.generate(system=SYSTEM_PROMPT, prompt="p")
    assert err.value.attempts == 3
    assert isinstance(err.value.last_error, OllamaTimeoutError)


def test_ollama_malformed_response_and_unavailable() -> None:
    malformed = OllamaClient(
        base_url="http://127.0.0.1:11434",
        model="local-model",
        max_retries=0,
        opener=FakeOpener(raw=b"not-json"),
    )
    with pytest.raises(OllamaResponseError):
        malformed.generate(system=SYSTEM_PROMPT, prompt="p")

    unavailable = OllamaClient(
        base_url="http://127.0.0.1:11434",
        model="local-model",
        max_retries=0,
        opener=FakeOpener(error=__import__("urllib.error").error.URLError("down")),
    )
    with pytest.raises(OllamaUnavailableError):
        unavailable.generate(system=SYSTEM_PROMPT, prompt="p")


def test_service_remains_functional_when_ai_unavailable(tmp_path: Path) -> None:
    db = Database(tmp_path / "j.db")
    db.initialize()
    # Simulate unavailable model: analyzer raises, but DB remains usable and no
    # partial analysis is saved.
    failing = OllamaClient(
        base_url="http://127.0.0.1:11434",
        model="local-model",
        max_retries=1,
        base_retry_delay_seconds=0,
        opener=FakeOpener(errors=[TimeoutError(), TimeoutError()]),
    )
    analyzer = IncidentAnalyzer(db, failing)
    _seed_event(db, "d1")
    with pytest.raises(OllamaMaxRetriesError):
        analyzer.analyze(
            delivery_id="d1",
            event="workflow_run",
            action="completed",
            repository="o/r",
            context={},
            payload={"workflow_run": {"conclusion": "failure"}},
        )
    assert load_analysis(db, "d1") is None
    assert analysis_count(db) == 0

    # System still functional: subsequent successful analysis works.
    ok = OllamaClient(
        base_url="http://127.0.0.1:11434",
        model="local-model",
        max_retries=0,
        opener=FakeOpener(raw=_envelope(VALID_ANALYSIS)),
    )
    analyzer2 = IncidentAnalyzer(db, ok, use_extended_analysis=False)
    saved = analyzer2.analyze(
        delivery_id="d1",
        event="workflow_run",
        action="completed",
        repository="o/r",
        context={},
        payload={"workflow_run": {"conclusion": "failure"}},
    )
    assert saved.severity == "high"
    assert load_analysis(db, "d1") is not None
