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
