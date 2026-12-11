"""Which addresses fetch_page may reach (search_plugin/url_policy.py, pure) -- written before the rules. A model is
told which page to fetch by whatever it reads (a search result, a mail, a document), so a URL is never trusted:
nothing on this machine or in the home network, only http(s) on the usual ports, every redirect checked again."""
import pytest

from search_plugin import url_policy as P


@pytest.mark.parametrize("url", [
    "https://example.org/", "http://example.org/a?b=c", "https://sub.example.org:443/x",
    "http://example.org:8080/", "https://xn--mnchen-3ya.de/",
])
def test_ordinary_public_urls(url):
    assert P.check_url(url).host


@pytest.mark.parametrize("url", [
    "ftp://example.org/", "file:///etc/passwd", "gopher://example.org", "javascript:alert(1)", "data:text/html,x",
    "example.org", "//example.org", "https://", "https://user:pw@example.org/", "https://example.org:22/",
    "https://example.org:6379/", "http://localhost/", "http://localhost.localdomain/", "http://foo.localhost/",
    "http://router.local/", "http://printer.lan/", "http://nas.home.arpa/", "http://internal/", "http://my-box/",
    "https://example.org/\nx", "https://exa mple.org/", "https://" + "a" * 260 + ".org/",
])
def test_refused_urls(url):
    with pytest.raises(P.UrlRefused):
        P.check_url(url)


def test_long_urls_are_refused():
    with pytest.raises(P.UrlRefused):
        P.check_url("https://example.org/" + "a" * P.MAX_URL_LENGTH)


@pytest.mark.parametrize("ip", [
    "93.184.215.14", "1.1.1.1", "2606:4700:4700::1111", "8.8.8.8",
])
def test_public_addresses(ip):
    P.check_address(ip)


@pytest.mark.parametrize("ip", [
    "127.0.0.1", "127.8.8.8", "10.0.0.1", "172.16.5.4", "192.168.1.1", "169.254.169.254", "100.64.0.1",
    "100.101.102.103", "0.0.0.0", "224.0.0.1", "255.255.255.255", "198.18.0.1", "192.0.2.1", "::1", "::",
    "fe80::1", "fc00::1", "fd12:3456::1", "ff02::1", "::ffff:127.0.0.1", "::ffff:192.168.0.1", "64:ff9b::7f00:1",
    "2001:db8::1", "not-an-ip",
])
def test_addresses_never_reached(ip):
    with pytest.raises(P.UrlRefused):
        P.check_address(ip)


def test_a_name_must_resolve_only_to_public_addresses():
    assert P.check_resolved("example.org", ["93.184.215.14"]) == "93.184.215.14"
    with pytest.raises(P.UrlRefused):
        P.check_resolved("example.org", [])
    with pytest.raises(P.UrlRefused):          # one bad address among good ones: refused (DNS answers rotate)
        P.check_resolved("evil.example", ["93.184.215.14", "127.0.0.1"])


def test_literal_ip_urls_are_checked_too():
    assert P.check_url("http://93.184.215.14/").host == "93.184.215.14"
    with pytest.raises(P.UrlRefused):
        P.check_url("http://127.0.0.1/")
    with pytest.raises(P.UrlRefused):
        P.check_url("http://[::1]/")
    with pytest.raises(P.UrlRefused):
        P.check_url("http://2130706433/")      # 127.0.0.1 as one number
    with pytest.raises(P.UrlRefused):
        P.check_url("http://0x7f.1/")


def test_redirects_are_counted_and_resolved():
    assert P.redirect_target("https://example.org/a/b", "../c") == "https://example.org/c"
    assert P.redirect_target("https://example.org/a", "https://other.example/x") == "https://other.example/x"
    with pytest.raises(P.UrlRefused):
        P.redirect_target("https://example.org/a", "http://127.0.0.1/")
    assert P.MAX_REDIRECTS <= 5
