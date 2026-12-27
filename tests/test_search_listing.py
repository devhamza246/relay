"""What a search engine reads in the page as served, before any script runs."""
from html.parser import HTMLParser
from pathlib import Path

PAGE = Path(__file__).parents[1] / "ui/index.html"


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.descriptions, self.links, self._open = [], {}, None
        self.feed(PAGE.read_text(encoding="utf-8"))

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta" and a.get("name") == "description":
            self.descriptions.append(a.get("content") or "")
        if tag == "a":
            self._open = a.get("href")
            self.links[self._open] = ""

    def handle_data(self, data):
        if self._open:
            self.links[self._open] += data

    def handle_endtag(self, tag):
        if tag == "a":
            self._open = None


def test_page_has_one_description_short_enough_to_show_whole():
    descriptions = Page().descriptions
    assert len(descriptions) == 1
    assert 70 <= len(descriptions[0]) <= 160


def test_page_links_to_the_portfolio_by_name():
    assert "Hamza Hameed" in Page().links.get("https://hamzacodes.dev", "")
