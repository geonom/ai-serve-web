"""A web page as readable text (stdlib only): the title and the visible text in reading order, without scripts,
styles, forms and navigation chrome; paragraphs and list items on their own lines. Tests: tests/test_textify.py."""
from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import List, Tuple

SKIP = {"script", "style", "noscript", "svg", "template", "iframe", "canvas", "form", "button", "select", "head"}
CHROME = {"nav", "footer", "aside"}
BLOCK = {"p", "div", "section", "article", "main", "header", "li", "ul", "ol", "table", "tr", "br", "h1", "h2", "h3",
         "h4", "h5", "h6", "blockquote", "pre", "figure", "figcaption", "dd", "dt", "hr"}
VOID = {"br", "hr", "img", "input", "meta", "link", "area", "base", "col", "embed", "source", "track", "wbr"}


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self.title: List[str] = []
        self.stack: List[Tuple[str, bool, bool]] = []   # (tag, started a skipped part, started a main part)
        self.skip = 0
        self.in_title = False
        self.title_done = False
        self.main_depth = 0                          # inside <main>, <article> or role="main"
        self.main_parts: List[str] = []
        self.lists: List[dict] = []                  # open <ul>/<ol>: their output, all text, link text, items
        self.in_link = 0

    def handle_starttag(self, tag, attrs):
        if tag == "title" and not self.title_done and not any(t == "svg" for t, _, _ in self.stack):
            self.in_title = True                    # the page's title -- not an SVG's <title> further down
            return
        if tag in VOID:
            if tag in ("br", "hr") and not self.skip:
                self._out("\n")
            return
        a = dict(attrs)
        if tag in ("ul", "ol") and not self.skip:
            self.lists.append({"parts": [], "main": [], "text": 0, "links": 0, "items": 0})
        if tag == "li" and self.lists:
            self.lists[-1]["items"] += 1
        if tag == "a":
            self.in_link += 1
        hidden = tag in SKIP or tag in CHROME or a.get("aria-hidden") == "true"
        main = tag in ("main", "article") or a.get("role") == "main"
        self.stack.append((tag, hidden, main))
        if main:
            self.main_depth += 1
        if hidden:
            self.skip += 1
        elif tag in BLOCK and not self.skip:
            self._out("\n")
            if tag == "li":
                self._out("- ")
            elif tag in ("h1", "h2", "h3"):
                self._out("\n")

    def _out(self, text):
        if self.lists:                     # held back until the list ends: a menu of links is dropped
            box = self.lists[-1]
            box["parts"].append(text)
            if self.main_depth:
                box["main"].append(text)
            return
        self.parts.append(text)
        if self.main_depth:
            self.main_parts.append(text)

    def _close_list(self):
        box = self.lists.pop()
        menu = box["items"] >= 5 and box["text"] and box["links"] / box["text"] >= 0.9
        if menu:
            return
        for name in ("parts", "main"):
            if self.lists:
                self.lists[-1][name] += box[name]
            else:
                (self.parts if name == "parts" else self.main_parts).extend(box[name])
        if self.lists:
            self.lists[-1]["text"] += box["text"]
            self.lists[-1]["links"] += box["links"]

    def handle_endtag(self, tag):
        if tag == "title" and self.in_title:
            self.in_title, self.title_done = False, True
            return
        if tag in VOID or not any(t == tag for t, _, _ in self.stack):
            return
        while self.stack:                      # close everything up to it (sloppy HTML)
            top, hidden, main = self.stack.pop()
            if hidden:
                self.skip = max(0, self.skip - 1)
            if top == tag:
                if tag in BLOCK and not self.skip:
                    self._out("\n")
            if main:
                self.main_depth = max(0, self.main_depth - 1)
            if top == "a":
                self.in_link = max(0, self.in_link - 1)
            if top in ("ul", "ol") and self.lists and not hidden:
                self._close_list()
            if top == tag:
                break

    def handle_data(self, data):
        if self.in_title:
            self.title.append(data)
        elif not self.skip:
            n = len(data.strip())
            for box in self.lists[-1:]:
                box["text"] += n
                if self.in_link:
                    box["links"] += n
            self._out(data)


def html_to_text(html: str) -> Tuple[str, str]:
    """(title, text) -- the main content when the page marks one (<main>, <article>, role="main"), else all of it."""
    p = _Text()
    try:
        p.feed(html)
        p.close()
    except Exception:          # html.parser is forgiving; anything left is dropped, not fatal
        pass
    while p.lists:             # lists never closed
        p._close_list()
    title = re.sub(r"\s+", " ", "".join(p.title)).strip()
    main = "".join(p.main_parts)
    body = main if len(main.strip()) >= 200 else "".join(p.parts)
    lines = [re.sub(r"[ \t\u00a0]+", " ", line).strip() for line in body.split("\n")]
    lines = [line for line in lines if line != "-"]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return title, text
