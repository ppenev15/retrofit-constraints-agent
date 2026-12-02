"""PVGIS requests carry only the 100 m grid cell centre and 1 kWp; results are cached per cell."""
import json

import httpx

from retrofit_agent import pvgis

BODY = {"inputs": {"meteo_data": {"radiation_db": "PVGIS-SARAH3"}},
        "outputs": {"totals": {"fixed": {"E_y": 1000.0}}}}


def test_cell_request_hides_home_position(monkeypatch, tmp_path):
    monkeypatch.setattr(pvgis, "CACHE_DIR", tmp_path)
    sent = []

    def fake_get(url, params, timeout):
        sent.append(params)
        return httpx.Response(200, json=BODY, request=httpx.Request("GET", url))
    monkeypatch.setattr(pvgis.httpx, "get", fake_get)

    a = pvgis.pvcalc(450012.3, 206077.7, 2.0, aspect=0)
    b = pvgis.pvcalc(450088.8, 206011.1, 3.5, aspect=0)   # same 100 m cell -> cache hit
    assert len(sent) == 1 and sent[0]["peakpower"] == 1
    assert a["id"] == b["id"] and a["annual_kwh"] == 2000 and b["annual_kwh"] == 3500
    centre = pvgis.cell_request(450050, 206050, 0)
    assert (sent[0]["lat"], sent[0]["lon"]) == (centre["lat"], centre["lon"])
    pvgis.pvcalc(450012.3, 206077.7, 2.0, aspect=-90)       # other aspect -> new request
    assert len(sent) == 2
    assert json.loads((tmp_path / "pvgis" / f"{a['id'][6:]}.json").read_text()) == BODY
