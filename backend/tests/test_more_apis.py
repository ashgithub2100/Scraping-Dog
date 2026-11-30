"""Google News v2, Google Maps and X Post: parsing, place acceptance, caching, X link handling."""
import asyncio

from app.agents import discovery
from app.agents.common import Candidate, Page
from app.services import gazetteer, scrapingdog


def test_news_results_keep_real_dates_and_direct_links_only():
    payload = {"news_results": [
        {"title": "जयपुर में कल बिजली कटौती", "link": "https://www.bhaskar.com/a.html", "source": {"name": "Dainik Bhaskar"},
         "iso_date": "2026-11-29T03:23:44.000Z", "thumbnail": "x"},
        {"title": "no link", "link": ""},
    ], "menu_links": [{"link": "https://api.scrapingdog.com/x?api_key=SECRET"}]}
    out = scrapingdog.normalize_news(payload)
    assert out == [{"title": "जयपुर में कल बिजली कटौती", "url": "https://www.bhaskar.com/a.html", "snippet": "",
                    "date": "2026-11-29T03:23:44.000Z", "domain": "bhaskar.com", "outlet": "Dainik Bhaskar"}]
    assert "SECRET" not in repr(out)


def test_maps_results_keep_coordinates_and_drop_key_links():
    payload = {"search_results": [
        {"title": "Jaisinghpura Khor", "place_id": "p1", "gps_coordinates": {"latitude": 26.95, "longitude": 75.87},
         "type": "Jaisinghpura Khor", "reviews_link": "https://api.scrapingdog.com/r?api_key=SECRET", "address": "Jaipur"},
        {"title": "no gps"}]}
    out = scrapingdog.normalize_maps(payload)
    assert len(out) == 1 and out[0]["lat"] == 26.95 and "SECRET" not in repr(out)


def test_place_is_accepted_only_inside_jaipur_and_when_it_is_the_area():
    area = {"title": "Ganga Vihar", "type": "Ganga Vihar", "lat": 26.95, "lng": 75.75}
    shop = {"title": "Sharma Sweets", "type": "Sweet shop", "lat": 26.95, "lng": 75.75}
    far = {"title": "Ganga Vihar", "type": "Ganga Vihar", "lat": 28.6, "lng": 77.2}  # Delhi
    assert discovery.pick_place("Ganga Vihar", [far, shop, area]) is area
    assert discovery.pick_place("गंगा विहार", [shop]) is None
    assert discovery.pick_place("गंगा विहार", [area]) is area  # Hindi name, Google says it is an area


def test_maps_place_is_cached_and_resolves_afterwards(tmp_path, monkeypatch):
    monkeypatch.setattr(gazetteer, "PLACES_FILE", tmp_path / "places.json")
    assert gazetteer.get_gazetteer().resolve("गंगा विहार") is None
    loc = gazetteer.save_maps_result("गंगा विहार", {"title": "Ganga Vihar", "lat": 26.951, "lng": 75.752, "place_id": "p"})
    assert loc.source == "google_maps" and loc.id.startswith("maps-")
    gz = gazetteer.get_gazetteer()  # file changed -> reloaded
    assert gz.resolve("गंगा विहार").id == loc.id and gz.get(loc.id).as_dict()["source"] == "google_maps"
    gazetteer.save_maps_result("शहर नहीं", None)
    assert gazetteer.maps_rejected("शहर नहीं")


def test_unknown_areas_are_looked_up_once_and_attached(tmp_path, monkeypatch):
    monkeypatch.setattr(gazetteer, "PLACES_FILE", tmp_path / "places.json")
    s = discovery.get_settings()
    monkeypatch.setattr(s, "maps_lookups_per_scan", 5)
    calls = []

    async def fake_maps(ctx, query, stage):
        calls.append(query)
        return [{"title": "Ganga Vihar", "type": "Ganga Vihar", "lat": 26.95, "lng": 75.75, "place_id": "p"}]

    monkeypatch.setattr(scrapingdog, "maps_search", fake_maps)

    class Ctx:
        async def emit(self, *a, **k):
            pass

    page = Page(url="https://e.example/a", domain="e.example", title="", snippet="", search_date=None)
    cand = Candidate(category="electricity_outage", kind="planned", page=page, localities=[],
                     unresolved_names=["गंगा विहार", "शहर"], event_start=None, event_end=None, published_at=None,
                     status_claim="scheduled", description="", impact={}, quote="", language="hi")
    asyncio.run(discovery.place_unknown_areas(Ctx(), [cand]))
    assert [l.name_en for l in cand.localities] == ["Ganga Vihar"] and cand.unresolved_names == ["शहर"]
    assert len(calls) == 1  # "शहर" (city) is a generic word: never looked up
    cand2 = Candidate(**{**cand.__dict__, "localities": [], "unresolved_names": ["गंगा विहार"]})
    asyncio.run(discovery.place_unknown_areas(Ctx(), [cand2]))
    assert len(calls) == 1 and cand2.localities  # cached: no second paid lookup


def test_x_status_links_are_read_not_skipped(monkeypatch):
    s = discovery.get_settings()
    tweet = {"url": "https://x.com/PatrikaRoyal/status/2122637345455583393", "domain": "x.com"}
    monkeypatch.setattr(s, "scrapingdog_x_enabled", False)
    assert not discovery.scrapeable(tweet)
    monkeypatch.setattr(s, "scrapingdog_x_enabled", True)
    assert discovery.scrapeable(tweet) and not discovery.scrapeable({"url": "https://x.com/PatrikaRoyal", "domain": "x.com"})
    assert discovery.x_time("Mon May 08 12:34:56 +0000 2023") == "2023-05-08T12:34:56+00:00"
