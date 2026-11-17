"""Connector interface and implementations.

A connector turns fetched content into a list of ExtractedItem. Parsing is deterministic and configured per
source (CSS selectors, feed keyword filters, JSON paths). An optional assisted-extraction step can be added
later behind the same interface; its output would still enter the review queue as low-confidence candidates.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from urllib.parse import urljoin

import feedparser
from bs4 import BeautifulSoup


class ParserError(Exception):
    pass


@dataclass
class ExtractedItem:
    title: str | None
    url: str | None
    fields: dict = field(default_factory=dict)

    def normalised(self) -> dict:
        f = {k: v for k, v in self.fields.items() if v not in (None, "")}
        f["title"] = clean(self.title)
        f["url"] = self.url
        if "closes_at_text" in f:
            f["closes_at"] = parse_date(f["closes_at_text"])
        if "opens_at_text" in f:
            f["opens_at"] = parse_date(f["opens_at_text"])
        if "amount_text" in f:
            f.update(parse_amount(f["amount_text"]))
        if "status_text" in f:
            f["status_hint"] = status_hint(f["status_text"])
        return {k: v for k, v in f.items() if v not in (None, "")}

    def confidence(self) -> str:
        n = self.normalised()
        if n.get("title") and n.get("url") and (n.get("closes_at") or n.get("amount_max")):
            return "high"
        if n.get("title") and n.get("url"):
            return "medium"
        return "low"


def clean(s: str | None) -> str | None:
    return re.sub(r"\s+", " ", s).strip() if s else s


MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def parse_date(text: str | None) -> str | None:
    if not text:
        return None
    t = text.strip()
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", t)
    if m:
        return date(int(m[1]), int(m[2]), int(m[3])).isoformat()
    m = re.search(r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})", t)
    if m and m[2][:3].lower() in MONTHS:
        return date(int(m[3]), MONTHS[m[2][:3].lower()], int(m[1])).isoformat()
    m = re.search(r"([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})", t)
    if m and m[1][:3].lower() in MONTHS:
        return date(int(m[3]), MONTHS[m[1][:3].lower()], int(m[2])).isoformat()
    return None


CUR = {"KES": "KES", "KSH": "KES", "KSHS": "KES", "SH": "KES", "USD": "USD", "US$": "USD", "$": "USD", "EUR": "EUR", "€": "EUR",
       "GHS": "GHS", "UGX": "UGX", "NGN": "NGN", "₦": "NGN", "ZAR": "ZAR", "R": "ZAR", "RWF": "RWF", "TZS": "TZS"}


def _num(s: str) -> float | None:
    s = s.replace(",", "").strip().lower()
    mult = 1
    if s.endswith("m") or s.endswith("million"):
        mult, s = 1_000_000, re.sub(r"(million|m)$", "", s).strip()
    elif s.endswith("k"):
        mult, s = 1_000, s[:-1]
    try:
        return float(s) * mult
    except ValueError:
        return None


def parse_amount(text: str | None) -> dict:
    if not text:
        return {}
    t = text.replace("–", "-").replace("—", "-")
    cur = None
    for k in sorted(CUR, key=len, reverse=True):
        if re.search(rf"(?<![A-Za-z]){re.escape(k)}(?![A-Za-z])", t, re.I):
            cur = CUR[k]
            break
    nums = [n for n in (_num(x) for x in re.findall(r"\d[\d,]*(?:\.\d+)?\s*(?:million|m|k)?", t, re.I)) if n is not None]
    out = {"currency": cur} if cur else {}
    if len(nums) >= 2:
        out.update(amount_min=min(nums[:2]), amount_max=max(nums[:2]))
    elif len(nums) == 1:
        if re.search(r"up to|maximum|max\.?", t, re.I):
            out["amount_max"] = nums[0]
        elif re.search(r"from|minimum|min\.?|at least", t, re.I):
            out["amount_min"] = nums[0]
        else:
            out["amount_max"] = nums[0]
    return out


def status_hint(text: str) -> str:
    t = text.lower()
    if re.search(r"\bclosed\b|no longer accept|deadline (has )?passed", t):
        return "closed"
    if re.search(r"opens? (on|soon)|upcoming|coming soon", t):
        return "upcoming"
    if re.search(r"\bopen\b|now accepting|apply now|applications are open", t):
        return "open"
    return "unknown"


def _select(node, spec: str, base_url: str) -> str | None:
    """Selector spec: 'css' for text, 'css@attr' for an attribute. '.' means the node itself."""
    sel, _, attr = spec.partition("@")
    el = node if sel in (".", "") else node.select_one(sel)
    if el is None:
        return None
    if attr:
        v = el.get(attr)
        return urljoin(base_url, v) if v and attr in ("href", "src") else v
    return clean(el.get_text(" "))


class Connector:
    type_name = "base"

    def parse(self, content: str, base_url: str, config: dict) -> list[ExtractedItem]:
        raise NotImplementedError


class HtmlListingConnector(Connector):
    """A page listing several opportunities. Config: item_selector + fields {title, url, closes_at_text, ...}."""
    type_name = "html_listing"

    def parse(self, content, base_url, config):
        if not config.get("item_selector") or "title" not in config.get("fields", {}):
            raise ParserError("html_listing needs item_selector and a title field")
        soup = BeautifulSoup(content, "html.parser")
        items = []
        for node in soup.select(config["item_selector"]):
            vals = {k: _select(node, v, base_url) for k, v in config["fields"].items()}
            title = vals.pop("title", None)
            url = vals.pop("url", None) or base_url
            if title:
                items.append(ExtractedItem(title, url, vals))
        return items


class HtmlPageConnector(Connector):
    """A single product/call page monitored for changes. Config: fields {...} selected from the whole page."""
    type_name = "html_page"

    def parse(self, content, base_url, config):
        soup = BeautifulSoup(content, "html.parser")
        vals = {k: _select(soup, v, base_url) for k, v in config.get("fields", {}).items()}
        title = vals.pop("title", None)
        if not title and soup.title:
            title = clean(soup.title.get_text())
        if not any(vals.values()) and not title:
            return []
        return [ExtractedItem(title, base_url, {k: v for k, v in vals.items() if k != "url"})]


class RssConnector(Connector):
    """RSS/Atom feed. Config: include_keywords (any), exclude_keywords (any)."""
    type_name = "rss"

    def parse(self, content, base_url, config):
        feed = feedparser.parse(content)
        if feed.bozo and not feed.entries:
            raise ParserError(f"feed could not be parsed: {feed.bozo_exception}")
        inc = [k.lower() for k in config.get("include_keywords", [])]
        exc = [k.lower() for k in config.get("exclude_keywords", [])]
        items = []
        for e in feed.entries:
            text = f"{e.get('title', '')} {e.get('summary', '')}".lower()
            if inc and not any(k in text for k in inc):
                continue
            if any(k in text for k in exc):
                continue
            summary = clean(BeautifulSoup(e.get("summary", ""), "html.parser").get_text(" "))
            items.append(ExtractedItem(e.get("title"), e.get("link"),
                                       {"summary": summary, "published_text": e.get("published"),
                                        "closes_at_text": _deadline_from(summary), "amount_text": _amount_from(summary)}))
        return items


class JsonApiConnector(Connector):
    """Official JSON API. Config: items_path (dotted), fields {title: 'name', url: 'link', closes_at_text: 'deadline'}."""
    type_name = "api"

    def parse(self, content, base_url, config):
        try:
            data = json.loads(content)
        except json.JSONDecodeError as e:
            raise ParserError(f"invalid JSON: {e}") from e
        for part in [p for p in config.get("items_path", "").split(".") if p]:
            data = data.get(part, []) if isinstance(data, dict) else []
        items = []
        for row in data if isinstance(data, list) else []:
            vals = {k: (str(row.get(v)) if row.get(v) is not None else None) for k, v in config.get("fields", {}).items()}
            title = vals.pop("title", None)
            url = vals.pop("url", None)
            if title:
                items.append(ExtractedItem(title, urljoin(base_url, url) if url else base_url, vals))
        return items


def _deadline_from(text: str | None) -> str | None:
    if not text:
        return None
    m = re.search(r"(deadline|closes?|closing date)[^.]{0,40}?(\d{1,2}\s+[A-Za-z]+\s+\d{4}|\d{4}-\d{2}-\d{2}|[A-Za-z]+\s+\d{1,2},?\s+\d{4})", text, re.I)
    return m[2] if m else None


def _amount_from(text: str | None) -> str | None:
    if not text:
        return None
    m = re.search(r"((?:KES|KSh|USD|US\$|EUR|€|GHS|UGX|NGN)\s?[\d,\.]+\s*(?:million|m|k)?(?:\s*(?:-|–|to)\s*(?:KES|KSh|USD|US\$|EUR|€)?\s?[\d,\.]+\s*(?:million|m|k)?)?)", text, re.I)
    return m[1] if m else None


CONNECTORS: dict[str, Connector] = {c.type_name: c for c in (HtmlListingConnector(), HtmlPageConnector(), RssConnector(), JsonApiConnector())}
