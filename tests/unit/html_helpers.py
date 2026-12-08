"""Small HTML parsing helpers for structural response assertions."""

from html.parser import HTMLParser


class TableHeaderParser(HTMLParser):
    """Collect table header attributes, rendered text, and the first link URL."""

    def __init__(self) -> None:
        super().__init__()
        self.headers: list[tuple[dict[str, str | None], str, str | None]] = []
        self._current: dict[str, str | None] | None = None
        self._text: list[str] = []
        self._link_href: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "th":
            self._current = attributes
            self._text = []
            self._link_href = None
        elif tag == "a" and self._current is not None and self._link_href is None:
            self._link_href = attributes.get("href")

    def handle_endtag(self, tag: str) -> None:
        if tag == "th" and self._current is not None:
            self.headers.append((self._current, "".join(self._text).strip(), self._link_href))
            self._current = None

    def handle_data(self, data: str) -> None:
        if self._current is not None:
            self._text.append(data)


def table_headers(html: str) -> list[tuple[dict[str, str | None], str, str | None]]:
    parser = TableHeaderParser()
    parser.feed(html)
    return parser.headers


def has_sort_header(html: str, label: str, aria_sort: str) -> bool:
    return any(
        attrs.get("scope") == "col"
        and attrs.get("aria-sort") == aria_sort
        and text == label
        and href is not None
        for attrs, text, href in table_headers(html)
    )
