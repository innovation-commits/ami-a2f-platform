"""Connector parsing units (no network)."""
import json

from a2f.discovery.connectors import CONNECTORS, parse_amount, parse_date


def test_json_api_connector():
    body = json.dumps({"data": {"calls": [{"name": "Agri Window", "link": "/c/1", "deadline": "2027-02-28", "amount": "Up to USD 100,000"},
                                          {"name": None, "link": "/c/2"}]}})
    items = CONNECTORS["api"].parse(body, "https://api.example.invalid/v1/",
                                    {"items_path": "data.calls", "fields": {"title": "name", "url": "link", "closes_at_text": "deadline", "amount_text": "amount"}})
    assert len(items) == 1
    n = items[0].normalised()
    assert n["url"] == "https://api.example.invalid/c/1" and n["closes_at"] == "2027-02-28"
    assert n["amount_max"] == 100000 and n["currency"] == "USD"


def test_html_page_connector_watches_single_page():
    html = "<html><head><title>Loan</title></head><body><h1>SME Loan</h1><p class='amt'>KES 50,000 - KES 2m</p></body></html>"
    items = CONNECTORS["html_page"].parse(html, "https://x.invalid/loan", {"fields": {"title": "h1", "amount_text": ".amt"}})
    n = items[0].normalised()
    assert n["title"] == "SME Loan" and n["amount_min"] == 50000 and n["amount_max"] == 2_000_000


def test_date_and_amount_parsing():
    assert parse_date("Closing date: March 3, 2027") == "2027-03-03"
    assert parse_date("Deadline 1st December 2026") == "2026-12-01"
    assert parse_date("no date here") is None
    assert parse_amount("€5,000")["currency"] == "EUR"
    assert parse_amount("at least KES 1 million") == {"currency": "KES", "amount_min": 1_000_000}
