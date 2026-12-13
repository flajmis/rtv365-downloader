import pytest

from conftest import row
from rtv365 import registry
from rtv365.sources.base import Source
from rtv365.web.app import create_app


class FakeSource(Source):
    name = "fake"
    LIB = {"id": 7, "title": "Filmi", "dir": "filmi"}
    RECS = [{"id": str(i), "title": f"Film {i}", "showName": "Tuji filmi", "broadcastDate": "2026-01-01 20:00:00",
             "duration": "5400", "expirationDate": "2999-01-01 00:00:00"} for i in range(1, 4)]

    def libraries(self):
        return [self.LIB]

    calls = []

    def search(self, library, page=1, page_size=30, show_ids=None, query=None, sort="date", order="desc"):
        self.calls.append((sort, order))
        recs = [r for r in self.RECS if not query or query.lower() in r["title"].lower()]
        return recs, len(recs)

    def to_row(self, library, r):
        return row(r["id"], title=r["title"], library=library["dir"])


@pytest.fixture
def client(env, monkeypatch):
    tmp, store = env
    monkeypatch.setitem(registry.SOURCES, "fake", FakeSource())
    app = create_app(store=store, source_name="fake")
    c = app.test_client()
    c.environ_base["HTTP_HOST"] = "localhost"
    c.csrf = app.csrf
    c.store = store
    return c


def post(c, url, **data):
    return c.post(url, data={"csrf": c.csrf, **data})


def test_titles_link_to_rtv365_page(client):
    html = client.get("/browse?lib=7").get_data(as_text=True)
    assert 'href="https://365.rtvslo.si/arhiv/tuji_filmi/1"' in html and 'target="_blank"' in html


def test_browse_search_and_add(client):
    assert b"Film 1" in client.get("/browse?lib=7").data
    assert b"Film 2" not in client.get("/browse?lib=7&q=film 1").data
    r = post(client, "/queue/add", lib="7", id=["1", "2"])
    assert r.status_code == 302
    page = client.get("/browse?lib=7").data
    assert page.count(b'class="st pending"') == 2   # queued rows are marked, not selectable
    assert {x["id"] for x in client.store.read()} == {"1", "2"}


def test_csrf_and_host_checks(client):
    assert client.post("/queue/1/remove").status_code == 403
    assert client.get("/browse", headers={"Host": "evil.example"}).status_code == 400


def test_queue_actions_and_status_api(client):
    client.store.add([row("1", status="failed")])
    assert client.post("/queue/1/retry", headers={"X-CSRF": client.csrf}).json["ok"]
    assert client.get("/api/status").json["counts"]["pending"] == 1
    assert b"Video 1" in client.get("/partials/queue").data
    assert client.post("/worker/pause", headers={"X-CSRF": client.csrf}).json["ok"]


def test_config_page_saves_and_validates(client, env):
    tmp, _ = env
    assert post(client, "/config", download_dir=str(tmp / "new"), web_host="127.0.0.1", web_port="9000").status_code == 302
    from rtv365.core import config
    assert config.get("web_port") == 9000 and config.download_dir() == tmp / "new"
    assert post(client, "/config", download_dir=str(tmp / "new"), web_port="0").status_code == 400
    assert "***" not in client.get("/api/config").get_data(as_text=True)


def test_token_required_when_configured(client):
    from rtv365.core import config
    config.save({"web_token": "s3cret"})
    assert client.get("/api/queue").status_code == 401
    assert client.get("/queue").status_code == 302
    assert client.get("/api/queue", headers={"Authorization": "Bearer s3cret"}).status_code == 200
    r = client.post("/login", data={"csrf": client.csrf, "token": "s3cret"})
    assert r.status_code == 302 and client.get("/queue").status_code == 200


def test_quality_selected_on_add_and_changed_in_queue(client):
    client.get("/browse?lib=7")  # the add handler only knows videos that were listed
    post(client, "/queue/add", lib="7", id=["1"], quality="720")
    post(client, "/queue/add", lib="7", id=["2"], quality="audio")
    post(client, "/queue/add", lib="7", id=["3"], quality="")
    post(client, "/queue/add", lib="7", id=["3"], quality="999")   # unknown value is ignored
    opts = {r["id"]: r["options"] for r in client.store.read()}
    assert opts == {"1": {"quality": 720}, "2": {"audio": True}, "3": {}}
    h = {"X-CSRF": client.csrf}
    assert client.post("/queue/3/quality", data={"value": "480"}, headers=h).json["ok"]
    assert client.store.read()[2]["options"] == {"quality": 480}
    client.store.update("3", status="downloaded")
    assert not client.post("/queue/3/quality", data={"value": "360"}, headers=h).json["ok"]


def titles(html):
    import re
    return re.findall(r">(Film \d)</a>", html)


def test_sort_options_use_api_sort_and_default_orders(client):
    FakeSource.calls.clear()
    client.get("/browse?lib=7")
    client.get("/browse?lib=7&sort=expiry")
    client.get("/browse?lib=7&sort=name&order=desc")
    client.get("/browse?lib=7&sort=bogus")
    assert FakeSource.calls == [("date", "desc"), ("expirationDate", "asc"), ("title", "desc"), ("date", "desc")]


def test_sort_by_status_uses_local_queue(client, monkeypatch):
    from rtv365.sources import rtv365 as rtv
    monkeypatch.setattr(rtv, "fetch_all", lambda *a, **k: FakeSource.RECS)
    client.get("/browse?lib=7")
    client.store.add([row("2", status="downloaded"), row("3", status="pending")])
    html = client.get("/browse?lib=7&sort=status").get_data(as_text=True)
    assert titles(html) == ["Film 3", "Film 2", "Film 1"]      # pending, downloaded, not queued
    html = client.get("/browse?lib=7&sort=status&order=desc").get_data(as_text=True)
    assert titles(html) == ["Film 1", "Film 2", "Film 3"]
