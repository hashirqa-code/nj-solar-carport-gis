import json
import math
import pytest
from shapely.geometry import box, mapping
import pipeline as p

def feat(g,cls="Other"):
    return {"type":"Feature","properties":{"ClassName":cls},"geometry":mapping(g)}

def test_clipping_ignores_building_and_outside():
    parcel=feat(box(-74.6,40.3,-74.59,40.31))
    a=box(-74.605,40.305,-74.595,40.315)
    v=p.pavement_proxy(parcel,[feat(a),feat(box(-74.599,40.301,-74.598,40.302),"Building")])
    expected=p.transform(p.METRIC,box(-74.6,40.3,-74.59,40.31).intersection(a)).area/p.ACRE_M2
    assert math.isclose(v["raw_other_acres"],expected,abs_tol=.002)
    assert v["other_pavement_proxy_equivalent_low"]<=v["other_pavement_proxy_equivalent_high"]

def test_empty_pavement_is_zero():
    v=p.pavement_proxy(feat(box(-74.6,40.3,-74.59,40.31)),[])
    assert v["raw_other_acres"]==0
    assert v["other_pavement_proxy_equivalent_low"]==0

def test_grid_covers_state():
    g=p.tiles()
    assert len(g)>100
    assert any(z[0]<-75.4 and z[1]<39 for z in g)
    assert any(z[2]>-74 and z[3]>41 for z in g)

def test_query_paginates_by_sorted_ids(monkeypatch):
    def mock(url,params=None,binary=False):
        if params.get("returnIdsOnly")=="true":return {"objectIds":[5,1,4,2,3]}
        ids=list(map(int,params["objectIds"].split(",")))
        return {"type":"FeatureCollection","features":[{"type":"Feature","properties":{"OBJECTID":i},"geometry":mapping(box(-74.6,40.3,-74.599,40.301))} for i in ids]}
    monkeypatch.setattr(p,"fetch",mock)
    features,total=p.query_features("https://example.test/0",[-75,39,-74,41],offset=2,limit=2)
    assert total==5 and [x["properties"]["OBJECTID"] for x in features]==[3,4]

def test_query_rejects_missing_polygons(monkeypatch):
    def mock(url,params=None,binary=False):
        if params.get("returnIdsOnly")=="true":return {"objectIds":[1,2]}
        return {"type":"FeatureCollection","features":[]}
    monkeypatch.setattr(p,"fetch",mock)
    with pytest.raises(RuntimeError,match="Incomplete feature batch"):
        p.query_features("https://example.test/0",[-75,39,-74,41])

def test_pavement_cap_rejects_incomplete_survey(monkeypatch):
    monkeypatch.setattr(p,"fetch",lambda *a,**k:{"objectIds":[1,2,3]})
    with pytest.raises(RuntimeError,match="exceeds cap"):
        p.query_features("https://example.test/0",[-75,39,-74,41],cap=2)

def test_source_failure_writes_audit(monkeypatch,tmp_path):
    monkeypatch.setattr(p,"check_services",lambda:(_ for _ in ()).throw(RuntimeError("no network")))
    from argparse import Namespace
    a=Namespace(out=str(tmp_path),tiles=1,per_tile=1,max_results=20,minimum_proxy=100,exclusions="")
    with pytest.raises(RuntimeError,match="no network"):
        p.run(a)
    audits=list(tmp_path.glob("*_audit.json"))
    assert len(audits)==1
    assert "no network" in json.loads(audits[0].read_text())["service_failure"]

def test_scan_uses_productive_backlog_and_fresh_geography(tmp_path):
    history = {"tiles": [
        {"tile": 0, "offset": 0, "returned_parcels": 25, "total_intersecting_parcels": 900, "candidates": 9, "status": "ok"},
        {"tile": 1, "offset": 0, "returned_parcels": 25, "total_intersecting_parcels": 500, "candidates": 4, "status": "ok"},
        {"tile": 2, "offset": 0, "returned_parcels": 25, "total_intersecting_parcels": 300, "candidates": 1, "status": "ok"},
        {"tile": 3, "offset": 0, "returned_parcels": 25, "total_intersecting_parcels": 300, "candidates": 0, "status": "ok"},
        {"tile": 10, "offset": 0, "returned_parcels": 1, "total_intersecting_parcels": 1, "candidates": 0, "status": "ok"},
    ]}
    (tmp_path / "2026-11-20_audit.json").write_text(json.dumps(history))
    state = {"cursor": 10, "tile_offsets": {"0": 25, "1": 25, "2": 25, "3": 25}}
    selected, cursor = p.choose_scan_tiles(tmp_path, state, 40, 6)
    assert selected[:2] == [0, 1]  # highest-yield unfinished areas first
    assert len(set(selected)) == len(selected) == 6
    assert 10 not in selected  # completed parcels are not scanned again
    assert selected[-3:] == [11, 12, 13]
    assert cursor == 14

def test_scan_retries_errors_without_losing_backlog(tmp_path):
    state = {"cursor": 15, "tile_offsets": {"4": 30}, "retry_tiles": [5]}
    selected, cursor = p.choose_scan_tiles(tmp_path, state, 40, 4)
    assert 5 in selected
    assert 4 in selected
    assert 15 in selected
    assert cursor > 15


def test_obvious_no_carport_sites_and_assessor_placeholders_are_prefiltered():
    assert not p.eligible_assessor_site({"PROP_LOC":"000 GLEN RD", "FAC_NAME":"SCHOOLS"})
    assert not p.eligible_assessor_site({"PROP_LOC":"1400 MAIN ST E", "FAC_NAME":"PARK"})
    assert not p.eligible_assessor_site({"PROP_LOC":"355 HARDING HWY", "FAC_NAME":"DEPOT-GARAGE"})
    assert not p.eligible_assessor_site({"PROP_LOC":"100 UNKNOWN RD", "FAC_NAME":"NATIONAL PARK"})
    assert not p.eligible_assessor_site({"PROP_LOC":"100 PUBLIC DR", "PROP_USE":"211"})
    assert p.eligible_assessor_site({"PROP_LOC":"75 CEDAR BRIDGE ROAD", "FAC_NAME":"MIDDLE SCHOOL"})
    assert p.eligible_assessor_site({"PROP_LOC":"300 EXAMPLE RD", "PROP_CLASS":"4A"})
