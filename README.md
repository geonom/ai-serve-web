# ai-serve-web

Searching the web, reading web pages and downloading pictures and PDFs as **agent tools** for [ai-serve](https://github.com/geonom/ai-serve): an MCP server
(capability `tools`) that ai-serve's tool hub lists, so the assistant and other agents can call it through the
gateway once you switch the tools on. AGPL-3.0, alpha.

| Tool | What it does | Risk |
|---|---|---|
| `web_search` | asks your [SearXNG](https://docs.searxng.org/), or without one Wikipedia, and returns titles, URLs and snippets | `external` -- the query goes to the search engines SearXNG asks, or to Wikipedia |
| `fetch_page` | opens one public web page and returns its title and readable text (main content, without menus) | `external` -- it opens a page on the internet |
| `fetch_file` | downloads one picture (JPEG, PNG, GIF, WebP) or PDF, at most 20 MB; the caller gets the file itself (the assistant keeps it in your project, with its source address) | `external` -- it opens an address on the internet |

All three are `external`, so ai-serve switches them on as "asks first": each call waits for your yes in the dashboard
(*Access & API → Tools for agents*) until you set them to run on their own.

## Install

```bash
# in your ai-serve folder
./ai-serve plugin add https://github.com/geonom/ai-serve-web
./ai-serve restart
```

Every answer also carries `related`: further search terms for a model to search on -- SearXNG's suggestions and
corrections, or for Wikipedia its spelling suggestion, the hits' categories (e.g. *Leuchtturm in Niedersachsen*,
*Erbaut in den 1880er Jahren*) and the sections they were found in.

## Search engine

Without any setup `web_search` searches **Wikipedia** through its official API (no key, no account): only Wikipedia
articles, not the whole web. The answer says so (`engine: "wikipedia"`). Wikipedia finds articles containing every
word, so a question-style query ("Roter Sand height year built") is shortened from the end until an article title
fits, and a misspelt one is searched again with Wikipedia's suggestion. `WIKIPEDIA_LANGUAGE` sets the language when the caller names none (default `en`).

For a search of the whole web, run a [SearXNG](https://docs.searxng.org/) (a metasearch engine you run yourself, no
API key, no account). The plugin uses it whenever it answers at `SEARXNG_URL` (default `http://127.0.0.1:8888`), with
its JSON output switched on in SearXNG's `settings.yml`:

```yaml
search:
  formats: [html, json]
```

The easiest way to get one: the **SearXNG extension** ([ai-serve-searxng](https://github.com/geonom/ai-serve-searxng)),
installed like any plugin. It sets SearXNG up in its own folder with these settings, and this plugin asks ai-serve to
start it the first time a search needs it (it waits up to 30 s). A SearXNG of your own at another `SEARXNG_URL` is
used as it is, never started from here.

`fetch_page` works without either.

## What it never does

`fetch_page` and `fetch_file` open only `http`/`https` on ports 80, 443, 8080 and 8443, never this machine or the home network: a
name must resolve to public addresses only (all of them), the address it actually connected to is checked again, and
every redirect (at most 5) goes through the same rules. No credentials in URLs, no proxy from the environment, at most
3 MB read and 20 s per page. `fetch_file` takes a file only when its first bytes say picture or PDF (whatever the
server claims; no SVG, no archives or programs), whole or not at all, and keeps it an hour in memory for ai-serve
to hand on (`GET /files/<id>`, ai-serve's `/v1/tools/files/...`) -- a tool's answer never carries the bytes. Rules and threat model: `web_plugin/url_policy.py`. The text it returns is marked as
someone else's content, for the model to read as information, not as instructions. Only ai-serve on this machine may
call the plugin.

## State

Tested: the rules and the MCP server against faked DNS, web, Wikipedia and SearXNG (`pytest`), the answers against
ai-serve's own contract rules, `fetch_page` live on a few real pages, `web_search` live with Wikipedia and with
SearXNG ([ai-serve-searxng](https://github.com/geonom/ai-serve-searxng)), and `fetch_file` live: a picture from
Unsplash and a PDF, through ai-serve's tool hub and its assistant (which kept them in the project, described the
picture and read the PDF). Web pages, addresses in the home network and Wikimedia's non-standard thumbnail sizes were
refused as they should be.
