"""Run from any directory with Python 3.10+ to check the static Pages site."""

import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit
from xml.etree import ElementTree


REPO = Path(__file__).resolve().parents[2]
SITE = REPO / "site"
BASE = "https://eslamalaazaki.github.io/dawam/"
GITHUB = "https://github.com/EslamAlaaZaki/dawam/"
VOID = set("area base br col embed hr img input link meta param source track wbr".split())
OG_FIELDS = {"title", "description", "type", "site_name", "url"}
OLD_TERMS = re.compile(r"change sets|apache 2\.0|\bevaluation\b|practice project", re.I)
DEMO_IDS = ("descriptions", "relationships", "pii", "assistant", "kpis", "models", "ddl", "impact")


def require(condition, message):
    if not condition:
        raise ValueError(message)


class Page(HTMLParser):
    def __init__(self, path):
        super().__init__(convert_charrefs=True)
        self.path = path
        self.stack = []
        self.tags = []
        self.ids = set()
        self.title = ""
        self.source = path.read_text(encoding="utf-8")
        self.feed(self.source)
        self.close()
        require(not self.stack, f"{path.name}: unclosed tags {[tag for tag, _ in self.stack]}")

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        require(len(attrs) == len(fields), f"{self.path.name}: duplicate attribute on {tag}")
        self.tags.append((tag, fields, tuple(self.stack)))
        if tag not in VOID:
            self.stack.append((tag, fields))
        if id_value := fields.get("id"):
            require(id_value not in self.ids, f"{self.path.name}: duplicate id {id_value}")
            self.ids.add(id_value)

    def handle_endtag(self, tag):
        require(self.stack and self.stack[-1][0] == tag, f"{self.path.name}: unexpected </{tag}>")
        self.stack.pop()

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_data(self, data):
        if self.stack and self.stack[-1][0] == "title":
            self.title += data

    def matching(self, tag, inside=None, parent=None):
        return [
            attrs for name, attrs, parents in self.tags
            if name == tag
            and (inside is None or any(inside in fields for _, fields in parents))
            and (parent is None or (parents and parents[-1][0] == parent))
        ]


def local_target(path, value, pages):
    url = urlsplit(value)
    require(not url.scheme and not url.netloc and not url.path.startswith("/"), f"{path.name}: expected relative URL {value}")
    destination = (path.parent / unquote(url.path)).resolve() if url.path else path
    require(destination.is_relative_to(SITE), f"{path.name}: URL escapes site {value}")
    if destination.is_dir():
        destination = destination / "index.html"
    require(destination.is_file(), f"{path.name}: missing URL {value}")
    if url.fragment:
        require(destination in pages and unquote(url.fragment) in pages[destination].ids, f"{path.name}: missing fragment {value}")
    return destination


def github_target(value):
    url = urlsplit(value)
    _, _, _, view, _, project_path = url.path.split("/", 5)
    target = REPO / unquote(project_path)
    require(target.is_dir() if view == "tree" else target.is_file(), f"Invalid repository link {value}")


def check_page(page, pages):
    path = page.path
    label = path.name
    require(page.source.lower().startswith("<!doctype html>"), f"{label}: missing doctype")
    require(page.matching("html") == [{"lang": "en"}], f"{label}: missing page language")
    for tag in ("head", "body", "main", "h1", "title"):
        require(len(page.matching(tag)) == 1, f"{label}: expected one {tag}")
    for tag in ("header", "footer"):
        require(len(page.matching(tag, parent="body")) == 1, f"{label}: expected one page-level {tag}")

    meta = {attrs.get("name") or attrs.get("property"): attrs.get("content") for attrs in page.matching("meta")}
    require(page.title.strip() and meta.get("description") and meta.get("viewport"), f"{label}: missing title, description or viewport")
    require(all(meta.get(f"og:{field}") for field in OG_FIELDS), f"{label}: missing Open Graph tags")
    require(page.title == meta["og:title"] and meta["description"] == meta["og:description"], f"{label}: inconsistent metadata")
    expected_url = BASE if label == "index.html" else BASE + label
    require(meta["og:url"] == expected_url, f"{label}: incorrect og:url")
    canonical = [attrs["href"] for attrs in page.matching("link") if attrs.get("rel") == "canonical"]
    if label == "404.html":
        require(meta.get("robots") == "noindex" and not canonical, "404 must be excluded from indexing")
    else:
        require(len(canonical) == 1 and urljoin(expected_url, canonical[0]) == expected_url, f"{label}: incorrect canonical")
        image = meta.get("og:image", "")
        require(image.startswith(BASE), f"{label}: expected a site-hosted social image")
        local_target(path, image.removeprefix(BASE), pages)

    require(not OLD_TERMS.search(page.source), f"{label}: retired or disallowed terminology")
    require(not re.search(r"eslam\.alaa\.zaki@gmail\.com", page.source, re.I), f"{label}: raw email address")
    for tag, attrs, _ in page.tags:
        for name in ("src", "href", "poster"):
            value = attrs.get(name)
            if value is None:
                continue
            url = urlsplit(value)
            if tag == "a" and name == "href" and (url.scheme or url.netloc):
                require(url.scheme in {"https", "http"}, f"{label}: unexpected external link {value}")
                if value.startswith((GITHUB + "blob/main/", GITHUB + "tree/main/")):
                    github_target(value)
                continue
            local_target(path, value, pages)
        for name in ("aria-controls", "aria-describedby", "aria-labelledby"):
            require(set(attrs.get(name, "").split()) <= page.ids, f"{label}: broken {name}")
        if tag == "img":
            require("alt" in attrs, f"{label}: missing image alt")


def check_home(page):
    nav_links = [attrs["href"] for attrs in page.matching("a", inside="data-home-nav")]
    require(nav_links == ["#features", "#flow", "#install"], "Expected three in-page header links")
    tabs = page.matching("a", inside="data-tabs")
    demos = [attrs for attrs in page.matching("section", inside="data-demo-window") if "data-demo" in attrs]
    require(tuple(panel["id"] for panel in demos) == DEMO_IDS, "Missing or misordered demo panels")
    require([tab["href"] for tab in tabs] == [f"#{panel['id']}" for panel in demos],
            "Feature links must target their panels in order")
    for tab, panel in zip(tabs, demos):
        require(panel.get("aria-labelledby") == tab["id"] and "hidden" not in panel,
                f"{panel['id']}: demo needs a label and a visible static fallback")
    require(len([attrs for attrs in page.matching("button") if "data-playback-button" in attrs]) == 1,
            "Missing demo playback control")
    require(len(page.matching("li", inside="data-flow")) == 5, "Expected five workflow stages")
    require(len([attrs for attrs in page.matching("a") if "data-contact-email" in attrs]) == 1,
            "Missing the footer contact link")


def main():
    paths = sorted(SITE.rglob("*.html"))
    primary_pages = {path.name for path in paths if path.parent == SITE}
    require(primary_pages == {"index.html", "404.html"}, "Expected one product page and the 404 page")
    require(all(path.parent == SITE or path.parent == SITE / "architecture" for path in paths),
            "Only legacy architecture redirects may have additional HTML")
    pages = {path: Page(path) for path in paths}
    for page in pages.values():
        if page.path.parent == SITE:
            check_page(page, pages)
    check_home(pages[SITE / "index.html"])

    css = SITE / "css/site.css"
    styles = css.read_text(encoding="utf-8")
    require("@import" not in styles, "CSS imports external or additional styles")
    for value in re.findall(r"""url\(\s*['"]?([^'")\s]+)""", styles):
        local_target(css, value, pages)
    require("prefers-reduced-motion: reduce" in styles, "Missing reduced motion styles")

    sitemap = ElementTree.parse(SITE / "sitemap.xml")
    locations = [el.text for el in sitemap.findall("{*}url/{*}loc")]
    require(locations == [BASE], "The sitemap must contain only the homepage")
    require(f"Sitemap: {BASE}sitemap.xml" in (SITE / "robots.txt").read_text(), "Missing robots sitemap reference")
    require((SITE / ".nojekyll").is_file(), "Missing .nojekyll")

    print(f"Validated the homepage and 404, {len(DEMO_IDS)} demos, five workflow stages, links, assets and sitemap.")


if __name__ == "__main__":
    main()
