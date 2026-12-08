from jarvis.database.database import Database
from jarvis.notifications.repository import list_due_deliveries
from jarvis.notifications.service import NotificationEngine, OutboxOnlyAdapter
from jarvis.web_monitoring import repository as repo
from jarvis.web_monitoring.diff import diff_content
from jarvis.web_monitoring.extractor import extract_content
from jarvis.web_monitoring.fetcher import FetchResult
from jarvis.web_monitoring.models import WebCheck
from jarvis.web_monitoring.service import enqueue_findings, evaluate_check


def test_full_flow_mocked_fetch_to_outbox(settings) -> None:
    db = Database(settings.db_path)
    db.initialize()
    monitor = repo.create_monitor(
        db,
        repo.WebMonitor(
            id=None,
            name="Example",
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
    # first fetch (baseline)
    fetch1 = FetchResult(
        monitor.url, monitor.url, 200, {"content-type": "text/html"}, b"<p>one</p>", 50, 9, False
    )
    ext1 = extract_content(
        fetch1.body, url=fetch1.final_url, content_type=fetch1.headers.get("content-type")
    )
    diff1 = diff_content(None, ext1)
    ev1 = evaluate_check(
        monitor=monitor,
        previous_state=None,
        previous_status=monitor.last_status,
        check_ok=True,
        http_status=200,
        latency_ms=50,
        content_hash=ext1.content_hash,
        diff=diff1,
        now="2026-12-08T00:01:00+00:00",
    )
    check1 = repo.save_check(
        db,
        WebCheck(
            None,
            monitor.id,
            "2026-12-08T00:01:00+00:00",
            "2026-12-08T00:01:00+00:00",
            ev1.result,
            200,
            50,
            monitor.url,
            ext1.content_hash,
            9,
            None,
            None,
            "fp",
            "w1",
            1,
        ),
    )
    repo.upsert_monitor_state(
        db,
        repo.WebMonitorState(
            monitor.id,
            check1.finished_at,
            check1.finished_at,
            None,
            0,
            1,
            200,
            50,
            None,
            ext1.content_hash,
            None,
            None,
            ext1.excerpt,
            check1.finished_at,
        ),
    )
    repo.release_monitor_claim(
        db,
        monitor_id=monitor.id,
        next_run_at="2026-12-08T00:02:00+00:00",
        now=check1.finished_at,
        last_status=ev1.last_status,
    )
    assert ev1.findings == ()

    # second fetch changed
    monitor2 = repo.load_monitor(db, monitor.id)
    state2 = repo.load_monitor_state(db, monitor.id)
    fetch2 = FetchResult(
        monitor.url, monitor.url, 200, {"content-type": "text/html"}, b"<p>two</p>", 60, 9, False
    )
    ext2 = extract_content(
        fetch2.body, url=fetch2.final_url, content_type=fetch2.headers.get("content-type")
    )
    prev = extract_content(b"<p>one</p>", url=monitor.url, content_type="text/html")
    diff2 = diff_content(prev, ext2)
    ev2 = evaluate_check(
        monitor=monitor2,
        previous_state=state2,
        previous_status=monitor2.last_status,
        check_ok=True,
        http_status=200,
        latency_ms=60,
        content_hash=ext2.content_hash,
        diff=diff2,
        now="2026-12-08T00:02:00+00:00",
    )
    check2 = repo.save_check(
        db,
        WebCheck(
            None,
            monitor.id,
            "2026-12-08T00:02:00+00:00",
            "2026-12-08T00:02:01+00:00",
            ev2.result,
            200,
            60,
            monitor.url,
            ext2.content_hash,
            9,
            None,
            None,
            "fp2",
            "w1",
            1,
        ),
    )
    for finding in ev2.findings:
        repo.save_finding(
            db,
            repo.WebFinding(
                None,
                monitor.id,
                check2.id,
                finding.kind,
                finding.severity_hint,
                finding.summary,
                "{}",
                finding.dedupe_key,
                check2.finished_at,
                None,
            ),
        )

    notifier = NotificationEngine(db, adapters=[OutboxOnlyAdapter("discord")])
    created = enqueue_findings(
        notifier, findings=ev2.notifications, now="2026-12-08T00:02:01+00:00"
    )
    assert len(created) == 1
    due = list_due_deliveries(db, now="2026-12-08T00:03:00+00:00")
    assert len(due) == 1
    assert due[0].adapter == "discord"
