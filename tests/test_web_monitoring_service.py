from jarvis.database.database import Database
from jarvis.notifications.repository import list_due_deliveries
from jarvis.notifications.service import NotificationEngine, OutboxOnlyAdapter
from jarvis.web_monitoring.diff import diff_content
from jarvis.web_monitoring.extractor import extract_content
from jarvis.web_monitoring.models import WebMonitor, WebMonitorState
from jarvis.web_monitoring.service import enqueue_findings, evaluate_check


def _monitor():
    return WebMonitor(
        id=1,
        name="Example",
        url="https://example.com/health",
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
    )


def _state(**kwargs):
    base = dict(
        monitor_id=1,
        last_check_at="2026-12-08T00:00:00+00:00",
        last_success_at="2026-12-08T00:00:00+00:00",
        last_failure_at=None,
        consecutive_failures=0,
        consecutive_successes=1,
        last_http_status=200,
        last_latency_ms=100,
        last_error=None,
        last_content_hash="old",
        last_etag=None,
        last_modified=None,
        last_snapshot_excerpt="old",
        updated_at="2026-12-08T00:00:00+00:00",
    )
    base.update(kwargs)
    return WebMonitorState(**base)


def test_up_to_down_creates_outage_finding() -> None:
    ev = evaluate_check(
        monitor=_monitor(),
        previous_state=_state(),
        previous_status="up",
        check_ok=False,
        http_status=503,
        latency_ms=100,
        content_hash=None,
        diff=None,
        error_kind="http_error",
        error_detail="503",
        now="2026-12-08T00:01:00+00:00",
    )
    assert ev.result == "failed"
    assert ev.last_status == "down"
    assert [f.kind for f in ev.findings] == ["outage"]
    assert ev.findings[0].priority.value == "P1"


def test_ongoing_down_does_not_spam() -> None:
    ev = evaluate_check(
        monitor=_monitor(),
        previous_state=_state(consecutive_failures=3, last_failure_at="2026-12-08T00:00:00+00:00"),
        previous_status="down",
        check_ok=False,
        http_status=503,
        latency_ms=100,
        content_hash=None,
        diff=None,
        error_kind="http_error",
        error_detail="503",
        now="2026-12-08T00:02:00+00:00",
    )
    assert ev.findings == ()


def test_down_to_up_creates_recovery() -> None:
    ev = evaluate_check(
        monitor=_monitor(),
        previous_state=_state(consecutive_failures=2, last_failure_at="2026-12-08T00:00:00+00:00"),
        previous_status="down",
        check_ok=True,
        http_status=200,
        latency_ms=90,
        content_hash="same",
        diff=diff_content(
            extract_content(b"same", url="u", content_type="text/plain"),
            extract_content(b"same", url="u", content_type="text/plain"),
        ),
        now="2026-12-08T00:03:00+00:00",
    )
    assert ev.result == "ok"
    assert [f.kind for f in ev.findings] == ["recovered"]


def test_content_change_creates_finding() -> None:
    prev = extract_content(b"<p>one</p>", url="u", content_type="text/html")
    cur = extract_content(b"<p>two</p>", url="u", content_type="text/html")
    ev = evaluate_check(
        monitor=_monitor(),
        previous_state=_state(last_content_hash=prev.content_hash),
        previous_status="up",
        check_ok=True,
        http_status=200,
        latency_ms=90,
        content_hash=cur.content_hash,
        diff=diff_content(prev, cur),
        now="2026-12-08T00:03:00+00:00",
    )
    assert ev.result == "changed"
    assert [f.kind for f in ev.findings] == ["content_changed"]
    assert ev.findings[0].dedupe_key == f"web:1:content:{prev.content_hash}:{cur.content_hash}"


def test_outbox_integration_uses_existing_notification_engine(settings) -> None:
    db = Database(settings.db_path)
    db.initialize()
    notifier = NotificationEngine(db, adapters=[OutboxOnlyAdapter("discord")])
    prev = extract_content(b"<p>one</p>", url="u", content_type="text/html")
    cur = extract_content(b"<p>two</p>", url="u", content_type="text/html")
    ev = evaluate_check(
        monitor=_monitor(),
        previous_state=_state(last_content_hash=prev.content_hash),
        previous_status="up",
        check_ok=True,
        http_status=200,
        latency_ms=90,
        content_hash=cur.content_hash,
        diff=diff_content(prev, cur),
        now="2026-12-08T00:03:00+00:00",
    )
    created = enqueue_findings(notifier, findings=ev.notifications, now="2026-12-08T00:03:00+00:00")
    assert len(created) == 1
    due = list_due_deliveries(db, now="2026-12-08T00:04:00+00:00")
    assert len(due) == 1
    assert due[0].adapter == "discord"


def test_status_change_creates_finding() -> None:
    prev = extract_content(b"<p>same</p>", url="u", content_type="text/html")
    cur = extract_content(b"<p>same</p>", url="u", content_type="text/html")
    ev = evaluate_check(
        monitor=_monitor(),
        previous_state=_state(last_content_hash=prev.content_hash, last_http_status=200),
        previous_status="up",
        check_ok=True,
        http_status=301,
        latency_ms=90,
        content_hash=cur.content_hash,
        diff=diff_content(prev, cur),
        now="2026-12-08T00:03:00+00:00",
    )
    assert ev.result == "ok"
    assert [f.kind for f in ev.findings] == ["status_changed"]
