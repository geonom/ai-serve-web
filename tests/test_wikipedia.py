"""Wikipedia's own search API as the search that needs no setup: the official API (automated use allowed when the
client names itself), only Wikipedia articles. The language becomes part of a host name, so only plain language codes
are accepted. Wikipedia is faked."""
import httpx
import pytest

from search_plugin import wikipedia as W


def fake(answer, status=200, seen=None):
    def handler(request):
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, json=answer)
    return httpx.MockTransport(handler)


ANSWER = {"query": {"search": [
    {"title": "Leuchtturm Roter Sand", "snippet": "Der <span class=\"searchmatch\">Leuchtturm</span> &amp; die Weser"},
    {"title": "Leuchtfeuer", "snippet": "Ein Leuchtfeuer ist ..."},
    {"title": "Leuchtturm Roter Sand", "snippet": "dup"},
]}}


async def test_results_become_article_links_with_plain_snippets():
    seen = []
    found = await W.search("Leuchtturm", 8, "de", transport=fake(ANSWER, seen=seen))
    hits = found.hits
    assert [h.url for h in hits] == ["https://de.wikipedia.org/wiki/Leuchtturm_Roter_Sand",
                                     "https://de.wikipedia.org/wiki/Leuchtfeuer"]
    assert hits[0].snippet == "Der Leuchtturm & die Weser"
    assert hits[0].engines == ["wikipedia"]
    req = seen[0]
    assert req.url.host == "de.wikipedia.org" and req.url.params["srsearch"] == "Leuchtturm"
    assert req.url.params["srlimit"] == "8" and req.url.params["format"] == "json"
    assert "ai-serve-search" in req.headers["user-agent"]


async def test_titles_with_special_characters_are_quoted():
    found = await W.search("x", 8, "en", transport=fake({"query": {"search": [{"title": "C++ (language)/history?"}]}}))
    hits = found.hits
    assert hits[0].url == "https://en.wikipedia.org/wiki/C%2B%2B_(language)/history%3F"


@pytest.mark.parametrize("given,host", [
    (None, "en.wikipedia.org"), ("de", "de.wikipedia.org"), ("de-DE", "de.wikipedia.org"), ("EN", "en.wikipedia.org"),
    ("zh-yue", "zh-yue.wikipedia.org"),
    ("evil.com/x", "en.wikipedia.org"), ("de.attacker", "en.wikipedia.org"), ("a" * 20, "en.wikipedia.org"),
    ("", "en.wikipedia.org"), (5, "en.wikipedia.org")])
async def test_only_plain_language_codes_reach_the_host_name(given, host):
    seen = []
    await W.search("x", 3, given, transport=fake({"query": {"search": []}}, seen=seen))
    assert seen[0].url.host == host and seen[0].url.scheme == "https"


async def test_default_language_from_the_environment(monkeypatch):
    monkeypatch.setenv("WIKIPEDIA_LANGUAGE", "fr")
    seen = []
    await W.search("x", 3, None, transport=fake({"query": {"search": []}}, seen=seen))
    assert seen[0].url.host == "fr.wikipedia.org"


async def test_errors_are_search_errors():
    with pytest.raises(W.SearchError):
        await W.search("x", 3, "en", transport=fake({}, status=503))

    def down(request):
        raise httpx.ConnectError("no")
    with pytest.raises(W.SearchError):
        await W.search("x", 3, "en", transport=httpx.MockTransport(down))
    with pytest.raises(W.SearchError):
        await W.search("x", 3, "en", transport=fake({"error": {"info": "bad"}}))


async def test_max_results_is_bounded():
    seen = []
    await W.search("x", 500, "en", transport=fake({"query": {"search": []}}, seen=seen))
    assert seen[0].url.params["srlimit"] == "20"


def answering(by_query):
    """A fake Wikipedia whose answer depends on the query: {srsearch: [titles]}; unknown -> no results."""
    asked = []

    def handler(request):
        if request.url.params.get("list") != "search":
            return httpx.Response(200, json={"query": {"pages": []}})
        q = request.url.params["srsearch"]
        asked.append(q)
        return httpx.Response(200, json={"query": {"search": [{"title": t, "snippet": ""} for t in by_query.get(q, [])]}})
    return httpx.MockTransport(handler), asked


async def test_a_question_style_query_is_shortened_until_an_article_title_fits():
    transport, asked = answering({
        "Leuchtturm Roter Sand Baujahr Höhe": ["Weser", "Hamburg"],
        "Leuchtturm Roter Sand": ["Roter Sand", "Alte Weser"],
    })
    found = await W.search("Leuchtturm Roter Sand Baujahr Höhe", 5, "de", transport=transport)
    hits = found.hits
    assert asked == ["Leuchtturm Roter Sand Baujahr Höhe", "Leuchtturm Roter Sand Baujahr", "Leuchtturm Roter Sand"]
    assert [h.title for h in hits] == ["Roter Sand", "Alte Weser", "Weser", "Hamburg"]


async def test_a_fitting_title_in_the_first_answer_needs_no_second_request():
    transport, asked = answering({"history of lighthouses": ["History of lighthouses", "Lighthouse"]})
    found = await W.search("history of lighthouses", 5, "en", transport=transport)
    hits = found.hits
    assert asked == ["history of lighthouses"] and hits[0].title == "History of lighthouses"


async def test_shortening_stops_at_one_word_and_after_a_few_requests():
    transport, asked = answering({})
    assert (await W.search("a b c d e f g h i j", 5, "en", transport=transport)).hits == []
    assert len(asked) <= 1 + W.MAX_SHORTER and all(q.strip() for q in asked)



def full_wiki(search_answers, categories=None, suggestion=None):
    """A fake Wikipedia: list=search answers per query (+ an optional spelling suggestion for unknown queries),
    prop=categories per title."""
    asked = []

    def handler(request):
        p = request.url.params
        if p.get("list") == "search":
            asked.append(("search", p["srsearch"]))
            items = search_answers.get(p["srsearch"], [])
            info = {"suggestion": suggestion} if suggestion and not items else {}
            return httpx.Response(200, json={"query": {"searchinfo": info, "search": items}})
        asked.append(("categories", p["titles"]))
        pages = [{"title": t, "categories": [{"title": c} for c in (categories or {}).get(t, [])]}
                 for t in p["titles"].split("|")]
        return httpx.Response(200, json={"query": {"pages": pages}})
    return httpx.MockTransport(handler), asked


async def test_related_terms_come_from_categories_sections_and_redirects():
    transport, asked = full_wiki(
        {"Roter Sand": [{"title": "Roter Sand", "snippet": "", "sectiontitle": "Bau"},
                        {"title": "Alte Weser", "snippet": "", "redirecttitle": "Leuchtturm Alte Weser"}]},
        categories={"Roter Sand": ["Kategorie:Leuchtturm in Niedersachsen", "Kategorie:Erbaut in den 1880er Jahren",
                                   "Kategorie:Wikipedia:Lesenswert"],
                    "Alte Weser": ["Kategorie:Leuchtturm in Niedersachsen", "Kategorie:Erbaut 1964"]})
    found = await W.search("Roter Sand", 5, "de", transport=transport)
    assert found.related[0] == "Leuchtturm in Niedersachsen"          # shared by both hits: first
    assert {"Erbaut in den 1880er Jahren", "Erbaut 1964", "Leuchtturm Alte Weser", "Roter Sand: Bau"} <= set(
        found.related)
    assert not any("Wikipedia" in r or r.startswith("Kategorie") for r in found.related)
    assert ("categories", "Roter Sand|Alte Weser") in asked


async def test_a_misspelt_query_uses_wikipedias_suggestion():
    transport, asked = full_wiki({"leuchtturm roter sand": [{"title": "Roter Sand", "snippet": ""}]},
                                 suggestion="leuchtturm roter sand")
    found = await W.search("Leuchturm Roter Sand", 5, "de", transport=transport)
    assert [h.title for h in found.hits] == ["Roter Sand"]
    assert ("search", "leuchtturm roter sand") in asked and found.related[0] == "leuchtturm roter sand"


async def test_related_terms_are_bounded_and_failures_cost_nothing():
    many = {"x": [{"title": f"T{i}", "snippet": ""} for i in range(8)]}
    transport, _ = full_wiki(many, categories={f"T{i}": [f"Category:C{i}-{j}" for j in range(10)] for i in range(8)})
    found = await W.search("x", 8, "en", transport=transport)
    assert len(found.related) <= W.MAX_RELATED

    def handler(request):
        if request.url.params.get("list") == "search":
            return httpx.Response(200, json={"query": {"search": [{"title": "A", "snippet": ""}]}})
        return httpx.Response(503)
    found = await W.search("A", 3, "en", transport=httpx.MockTransport(handler))
    assert [h.title for h in found.hits] == ["A"] and found.related == []
