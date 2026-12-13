import httpx
import pytest

from atlas.fetch import AccessBlocked, Fetcher


def install_client(fetcher, handler):
    fetcher.client.close()
    fetcher.client = httpx.Client(transport=httpx.MockTransport(handler))


def test_cache_reuses_original_observation_across_fetchers(lab_source, tmp_path, monkeypatch):
    monkeypatch.setattr("atlas.fetch.time.sleep", lambda seconds: None)
    requests = []

    def handler(request):
        requests.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:")
        return httpx.Response(200, text="<main>page</main>", headers={"content-type": "text/html"})

    with Fetcher(lab_source, tmp_path) as first:
        install_client(first, handler)
        page = first.fetch(lab_source.url)
    with Fetcher(lab_source, tmp_path) as second:
        install_client(second, handler)
        cached = second.fetch(lab_source.url)
    assert len(requests) == 2
    assert cached.acquisition == "replay"
    assert cached.observed_at == page.observed_at


def test_rate_limit_stops_and_persists_host_cooldown(lab_source, tmp_path, monkeypatch):
    monkeypatch.setattr("atlas.fetch.time.sleep", lambda seconds: None)
    requests = []

    def handler(request):
        requests.append(str(request.url))
        return httpx.Response(429, headers={"Retry-After": "600"})

    with Fetcher(lab_source, tmp_path) as fetcher:
        install_client(fetcher, handler)
        with pytest.raises(AccessBlocked):
            fetcher.request(lab_source.url)
    with Fetcher(lab_source, tmp_path) as fetcher:
        install_client(fetcher, handler)
        with pytest.raises(AccessBlocked, match="cooling down"):
            fetcher.request(lab_source.url)
    assert len(requests) == 1


def test_redirect_to_other_host_is_never_requested(lab_source, tmp_path, monkeypatch):
    monkeypatch.setattr("atlas.fetch.time.sleep", lambda seconds: None)
    requests = []

    def handler(request):
        requests.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:")
        return httpx.Response(302, headers={"Location": "https://other.example/"})

    with Fetcher(lab_source, tmp_path) as fetcher:
        install_client(fetcher, handler)
        with pytest.raises(AccessBlocked):
            fetcher.fetch(lab_source.url)
    assert all("other.example" not in url for url in requests)


def test_robots_interval_is_shared_across_fetcher_instances(lab_source, tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr("atlas.fetch.time.time", lambda: clock[0])
    monkeypatch.setattr("atlas.fetch.time.monotonic", lambda: clock[0])
    monkeypatch.setattr(
        "atlas.fetch.time.sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )
    requests = []

    def handler(request):
        requests.append((str(request.url), clock[0]))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:\nCrawl-delay: 5")
        return httpx.Response(200, text="<main>page</main>", headers={"content-type": "text/html"})

    with Fetcher(lab_source, tmp_path) as first:
        install_client(first, handler)
        first.fetch(lab_source.url)
    with Fetcher(lab_source, tmp_path) as second:
        install_client(second, handler)
        second.fetch("https://www.gen.cam.ac.uk/another-profile")
    assert len(requests) == 3
    assert requests[1][1] - requests[0][1] >= 5
    assert requests[2][1] - requests[1][1] >= 5
