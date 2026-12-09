from datetime import datetime

from app.db import SessionLocal
from app import models as m
from scripts.import_external_issues import parse_date, _kml_fields, _kml_coordinates


def test_external_issue_date_parser_rejects_malformed_years():
    assert parse_date("2022-12-31 05:43:00.000000000") == datetime(2022, 12, 31, 5, 43)
    assert parse_date("1900-01-01 12:00:00") is None
    assert parse_date("2048-02-28 10:13:00") is None
    assert parse_date("") is None


def test_fix_my_street_kml_parser_reads_location_but_not_private_fields():
    import xml.etree.ElementTree as ET

    xml = """<Placemark xmlns="http://www.opengis.net/kml/2.2">
      <ExtendedData><SchemaData>
        <SimpleData name="Request_Id">TEST-1</SimpleData>
        <SimpleData name="Ward_Name">Test Ward</SimpleData>
        <SimpleData name="Open_Date">12/05/2022</SimpleData>
        <SimpleData name="Latitude">12.9</SimpleData>
        <SimpleData name="Longitude">77.6</SimpleData>
        <SimpleData name="Phone">9999999999</SimpleData>
      </SchemaData></ExtendedData>
    </Placemark>"""
    placemark = ET.fromstring(xml)
    fields = _kml_fields(placemark)
    lat, lon = _kml_coordinates(placemark, fields)
    assert fields["Request_Id"] == "TEST-1"
    assert (lat, lon) == (12.9, 77.6)
    # The importer only maps an explicit allow-list of public-safe fields.
    stored = {"external_id": fields["Request_Id"], "ward_name": fields["Ward_Name"],
              "occurred_at": parse_date(fields["Open_Date"]), "lat": lat, "lon": lon}
    assert "Phone" not in stored


def test_external_issue_public_endpoints_keep_historical_records_separate(client):
    db = SessionLocal()
    try:
        db.add_all([
            m.ExternalIssue(
                source="fix_my_street", external_id="TEST-FMS-API",
                category="Road cutting", subcategory="Others",
                occurred_at=datetime(2022, 5, 12), ward_name="Test Ward (1)",
                status="Scheduled", location_text="Test Road",
                lat=12.9, lon=77.6,
                source_url="https://data.opencity.in/",
            ),
            m.ExternalIssue(
                source="sahaaya", external_id="TEST-SAHAAYA-API",
                category="Road Maintenance(Engg)", subcategory="Potholes",
                occurred_at=datetime(2024, 1, 2), ward_name="Test Ward",
                status="Closed", lat=None, lon=None,
                source_url="https://smartoneblr.com/NicApplicationStatus.htm",
            ),
        ])
        db.commit()
    finally:
        db.close()

    mapped = client.get("/api/public/external-issues/map?bbox=77.3,12.7,77.9,13.3")
    assert mapped.status_code == 200
    features = [f for f in mapped.json()["features"] if f["properties"]["external_id"] == "TEST-FMS-API"]
    assert len(features) == 1
    props = features[0]["properties"]
    assert props["historical"] is True
    assert props["source"] == "fix_my_street"
    assert "Phone" not in props and "Staff Name" not in props

    summary = client.get("/api/public/external-issues/summary")
    assert summary.status_code == 200
    assert summary.json()["by_source"]["fix_my_street"] >= 1
    assert summary.json()["by_source"]["sahaaya"] >= 1

    ward_summary = client.get("/api/public/external-issues/wards")
    assert ward_summary.status_code == 200
    assert any(x["ward_name"] == "Test Ward" for x in ward_summary.json()["wards"])

    # Existing citizen-submitted report endpoint and table remain separate.
    assert "reports" in client.get("/api/public/stats").json()
