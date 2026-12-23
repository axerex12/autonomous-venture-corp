import httpx

from avc import web
from avc.web import Web, html_to_text, public_address


def test_only_the_open_web_can_be_read():
    for url in ("http://127.0.0.1:1234/v1", "http://192.168.1.1/", "http://localhost/", "file:///etc/passwd", "http://169.254.169.254/latest"):
        assert not public_address(url)
        assert "not an address on the open web" in Web().read(url)


def test_a_redirect_into_the_home_network_is_refused(monkeypatch):
    monkeypatch.setattr(web, "public_address", lambda url: "evil" in url)
    pages = httpx.MockTransport(lambda r: httpx.Response(404) if r.url.path == "/robots.txt" else httpx.Response(302, headers={"location": "http://10.0.0.1/"}))
    assert "not an address on the open web" in Web(pages).read("http://evil.example/")


def test_robots_txt_is_kept(monkeypatch):
    monkeypatch.setattr(web, "public_address", lambda url: True)
    pages = httpx.MockTransport(lambda r: httpx.Response(200, text="User-agent: *\nDisallow: /private") if r.url.path == "/robots.txt"
                                else httpx.Response(200, html="<p>" + "word " * 40))
    assert "does not allow" in Web(pages).read("https://a.example/private/x")
    assert "word word" in Web(pages).read("https://a.example/open")


def test_search_results(monkeypatch):
    html = '<div class="result results_links"><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fa.example%2F">A <b>box</b></a><a class="result__snippet">nice &amp; small</a></div>'
    found = Web(httpx.MockTransport(lambda r: httpx.Response(200, text=html))).search("box")
    assert found == "1. A box\n   https://a.example/\n   nice & small"


def test_page_text():
    title, text = html_to_text("<head><title>T</title><style>x</style></head><nav>menu</nav><h1>Hi</h1><p>a  b</p><script>1</script>")
    assert (title, text) == ("T", "# Hi\na b")


def test_a_search_that_does_not_work_is_not_an_empty_market(monkeypatch):
    """2026-12-23: the search wanted a break, and the agents wrote down that nobody wants anything."""
    clock, asked = [0.0], []
    monkeypatch.setattr(web.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(web.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    answer = {"duck": httpx.Response(202, text="<p>Select all squares with a duck</p>")}

    def site(r):
        if "duckduckgo" in r.url.host:
            asked.append(clock[0])
            return answer["duck"]
        return httpx.Response(200, json={"hits": []})

    w = Web(httpx.MockTransport(site))
    said = w.search("lamps")
    assert "NOT WORKING" in said and "says nothing about what exists" in said
    assert "NOT WORKING" in w.search("tables") and len(asked) == 1  # it is left alone for a while
    clock[0] += web.BREAK + 1
    answer["duck"] = httpx.Response(200, text='<div class="no-results">No results.</div>')
    assert "The search works, but found no page" in w.search("lamps")
    w.search("chairs")
    assert asked[-1] - asked[-2] >= web.PAUSE
