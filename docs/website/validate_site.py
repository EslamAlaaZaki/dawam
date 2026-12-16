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
        require(not self.stack, f"{path.name}: unclosed tags {self.stack}")

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        require(len(attrs) == len(fields), f"{self.path.name}: duplicate attribute on {tag}")
        self.tags.append((tag, fields))
        if tag not in VOID:
            self.stack.append(tag)
        if id_value := fields.get("id"):
            require(id_value not in self.ids, f"{self.path.name}: duplicate id {id_value}")
            self.ids.add(id_value)

    def handle_endtag(self, tag):
        require(self.stack and self.stack[-1] == tag, f"{self.path.name}: unexpected </{tag}>")
        self.stack.pop()

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_data(self, data):
        if self.stack and self.stack[-1] == "title":
            self.title += data

    def matching(self, tag):
        return [attrs for name, attrs in self.tags if name == tag]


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
    for tag in ("head", "body", "header", "main", "h1", "footer", "title"):
        require(len(page.matching(tag)) == 1, f"{label}: expected one {tag}")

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
    for tag, attrs in page.tags:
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


def main():
    pages = {path: Page(path) for path in sorted(SITE.glob("*.html"))}
    for page in pages.values():
        check_page(page, pages)

    css = SITE / "css/site.css"
    styles = css.read_text(encoding="utf-8")
    require("@import" not in styles, "CSS imports external or additional styles")
    for value in re.findall(r"""url\(\s*['"]?([^'")\s]+)""", styles):
        local_target(css, value, pages)
    require("prefers-reduced-motion: reduce" in styles, "Missing reduced motion styles")

    sitemap = ElementTree.parse(SITE / "sitemap.xml")
    locations = [el.text for el in sitemap.findall("{*}url/{*}loc")]
    expected = {BASE if path.name == "index.html" else BASE + path.name for path in pages if path.name != "404.html"}
    require(len(locations) == len(expected) and set(locations) == expected, "Sitemap pages do not match indexable HTML")
    require(f"Sitemap: {BASE}sitemap.xml" in (SITE / "robots.txt").read_text(), "Missing robots sitemap reference")
    require((SITE / ".nojekyll").is_file() and not (SITE / "architecture").exists(), "Unwanted Pages processing or diagram copies")

    shot_list = (REPO / "docs/website/shot-list.md").read_text(encoding="utf-8")
    slots = [attrs["data-capture"] for page in pages.values() for tag, attrs in page.tags if tag == "figure" and "data-capture" in attrs]
    tracked_slots = re.findall(r"^\| ([a-z]+) \|.*`assets/captures/", shot_list, re.M)
    require(len(slots) == len(set(slots)) and set(slots) == set(tracked_slots), "Capture placeholders and shot list differ")
    print(f"Validated {len(pages)} HTML documents, {len(locations)} sitemap URLs and {len(slots)} documented capture slots.")


if __name__ == "__main__":
    main()
