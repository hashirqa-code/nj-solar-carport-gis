import json
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET
from shapely.geometry import box
from enrich_reports import parking_evidence,osm_query,write_xlsx

def _way(coords, tags, number=1):
    return {"type":"way","id":number,"tags":tags,
            "geometry":[{"lon":x,"lat":y} for x,y in coords]}

def test_osm_only_parking_follows_parcel_polygon():
    target=box(-74.61,40.34,-74.60,40.35)
    parking=box(-74.605,40.345,-74.601,40.349)
    nearby=box(-74.612,40.345,-74.611,40.349)
    xs=[
      _way(list(parking.exterior.coords),{"amenity":"parking","capacity":"65"},10),
      _way(list(nearby.exterior.coords),{"amenity":"parking","capacity":"500"},11),
      _way(list(parking.exterior.coords),{"amenity":"parking","parking":"multi-storey"},12)]
    v=parking_evidence(target,xs)
    assert v["osm_surface_parking_acres"]>0
    assert v["osm_parking_capacity_published"]==65
    assert "way/10" in v["osm_parking_feature_ids"]
    assert "way/11" not in v["osm_parking_feature_ids"]

def test_solar_in_parcel_is_flagged():
    g=box(-74.61,40.34,-74.60,40.35)
    sun=box(-74.608,40.347,-74.607,40.348)
    v=parking_evidence(g,[_way(list(sun.exterior.coords),{"power":"generator","generator:source":"solar"},90)])
    assert "SOLAR FEATURE" in v["osm_solar_warning"]
    assert not v["osm_parking_feature_ids"]

def test_xlsx_valid_openxml(tmp_path):
    p=tmp_path/"test.xlsx"
    write_xlsx(p,[("Solar Carport Leads",[["Rank","Address"],[1,"100 Main St"]],[12,28]),
                  ("Method and Audit",[["Field","Explanation"],["Stalls","Unknown"]],[20,30])])
    with zipfile.ZipFile(p) as z:
        assert z.testzip() is None
        tree=ET.fromstring(z.read("xl/workbook.xml"))
        ns={"m":"http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        names=[node.attrib["name"] for node in tree.findall("m:sheets/m:sheet",ns)]
        assert names==["Solar Carport Leads","Method and Audit"]
        sheet=ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
        assert len(sheet.findall("m:sheetData/m:row",ns))==2


def test_zero_candidate_gis_day_produces_empty_excel(tmp_path):
    import json
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import enrich_reports as e
    day=datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    (tmp_path/f"{day}_audit.json").write_text('{"succeeded_tiles": 4}')
    e.run(tmp_path)
    data=json.loads((tmp_path/f"{day}_enrichment_audit.json").read_text())
    assert data["candidate_count"]==0 and data["osm_query_failures"]==0
    with zipfile.ZipFile(tmp_path/f"{day}_NJ_solar_carport_prospects.xlsx") as z:
        assert z.testzip() is None


def test_enrichment_uses_gis_audit_not_hosting_audit(tmp_path):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import enrich_reports as e
    day=datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    (tmp_path/f"{day}_audit.json").write_text(json.dumps({
        "succeeded_tiles": 4,
        "source_health": {"NJGIN parcels": {"url": "https://gis-source.example.test/parcels"}}
    }))
    (tmp_path/f"{day}_hosting_audit.json").write_text('{"succeeded_tiles": 999}')
    e.run(tmp_path)
    with zipfile.ZipFile(tmp_path/f"{day}_NJ_solar_carport_prospects.xlsx") as z:
        xml=z.read("xl/worksheets/sheet2.xml").decode("utf-8")
        assert "gis-source.example.test/parcels" in xml


def test_repeated_osm_failures_are_short_circuited_with_explicit_audit(tmp_path, monkeypatch):
    import csv
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from shapely.geometry import mapping
    import enrich_reports as e

    day=datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    (tmp_path/f"{day}_audit.json").write_text(json.dumps({"succeeded_tiles": 4}))
    geometry=json.dumps(mapping(box(-74.61,40.34,-74.60,40.35)))
    with (tmp_path/f"{day}_provisional_parcels.csv").open("w",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=["address","municipality","parcel_polygon_geojson","candidate_other_acres","largest_other_piece_acres","tax_class"])
        writer.writeheader()
        for n in range(5):
            writer.writerow({"address":f"{n+1} MAIN ST","municipality":"TEST TWP","parcel_polygon_geojson":geometry,
                "candidate_other_acres":"2.0","largest_other_piece_acres":"1.5","tax_class":"4A"})

    queries=[]
    def unavailable(bounds):
        queries.append(bounds)
        return [], "", "ERROR: timeout"
    monkeypatch.setattr(e,"osm_query",unavailable)
    e.run(tmp_path,max_imagery=0)
    assert len(queries)==3
    data=json.loads((tmp_path/f"{day}_enrichment_audit.json").read_text())
    assert data["candidate_count"]==5
    assert data["osm_query_failures"]==3
    assert data["osm_skipped_due_to_outage"]==2
    with (tmp_path/f"{day}_enriched_candidates.csv").open(newline="",encoding="utf-8-sig") as f:
        result=list(csv.DictReader(f))
    assert sum(x["osm_status"]=="SKIPPED_SOURCE_OUTAGE" for x in result)==2
    assert all(x["parking_stalls_verified"] in ("","NO") for x in result)
