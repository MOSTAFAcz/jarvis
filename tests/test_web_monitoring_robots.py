from jarvis.web_monitoring.robots import RobotsPolicy


class _Res:
    def __init__(self, status_code, body=b"", truncated=False):
        self.status_code = status_code
        self.body = body
        self.truncated = truncated


def test_robots_disallow_and_cache(monkeypatch):
    calls = {"n": 0}

    def fake_fetch(url, **kwargs):
        calls["n"] += 1
        return _Res(200, b"User-agent: *\nDisallow: /private\n")

    policy = RobotsPolicy(ttl_seconds=3600)
    allowed, reason = policy.is_allowed(
        "https://example.com/private/x", fetcher=fake_fetch, resolver=lambda h, p: ["93.184.216.34"]
    )
    assert allowed is False
    assert reason == "fetched"
    allowed2, reason2 = policy.is_allowed(
        "https://example.com/private/y", fetcher=fake_fetch, resolver=lambda h, p: ["93.184.216.34"]
    )
    assert allowed2 is False
    assert reason2 == "cache"
    assert calls["n"] == 1


def test_robots_allow_on_404():
    def fake_fetch(url, **kwargs):
        return _Res(404, b"")

    policy = RobotsPolicy()
    allowed, reason = policy.is_allowed("https://example.com/ok", fetcher=fake_fetch)
    assert allowed is True


def test_robots_conservative_on_error():
    def fake_fetch(url, **kwargs):
        raise RuntimeError("boom")

    policy = RobotsPolicy()
    allowed, reason = policy.is_allowed("https://example.com/ok", fetcher=fake_fetch)
    assert allowed is False
    assert reason == "robots_error"


def test_robots_denies_on_unsafe():
    def fake_fetch(url, **kwargs):
        raise RuntimeError("should not be called")

    policy = RobotsPolicy()
    allowed, reason = policy.is_allowed("http://127.0.0.1/", fetcher=fake_fetch)
    assert allowed is False
    assert reason == "robots_unsafe"
