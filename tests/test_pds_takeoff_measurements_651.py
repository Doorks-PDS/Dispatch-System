"""Regression coverage for field takeoff datums and independent door / frame values."""
import asyncio
from io import BytesIO
from types import SimpleNamespace

import pytest
from pypdf import PdfReader

from app.routers import pds_takeoffs as takeoffs


def save_and_read(tmp_path, **fields):
    async def json_body():
        return dict(job_number="TEST-01", **fields)

    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path)),
        state=SimpleNamespace(auth_user={"name": "Fixture technician"}),
        session={"active_platform": "pds"},
        json=json_body,
    )
    item = asyncio.run(takeoffs.create_takeoff(request))["item"]
    return item, PdfReader(BytesIO(takeoffs.saved_takeoff_pdf(item["id"], request).body))


def test_combined_leaf_and_frame_keep_independent_measurement_references(tmp_path):
    item, pdf = save_and_read(
        tmp_path, takeoff_type="Single Hollow Metal Door & Frame", measurement_reference="hinge_top_edge",
        hinge_top="7 1/8 in", frame_hinge_top="7 1/4 in", lock_center="39 in", frame_strike_center="39 1/8 in",
    )
    fields = pdf.get_fields()
    for key in ("hinge_top", "frame_hinge_top", "lock_center", "frame_strike_center"):
        assert fields["diagram_" + key]["/V"] == item[key]
    assert "top of the door leaf" in pdf.pages[1].extract_text()
    assert "underside of the frame head" in pdf.pages[2].extract_text()


@pytest.mark.parametrize("variant", ["Single Hollow Metal Door", "Single Hollow Metal Frame"])
def test_old_hinge_center_values_keep_the_original_convention(tmp_path, variant):
    item, pdf = save_and_read(tmp_path, takeoff_type=variant, hinge_top="7 in")
    assert "measurement_reference" not in item
    assert pdf.get_fields()["diagram_hinge_top"]["/V"] == "7 in"
    assert "Top hinge center" in pdf.pages[1].extract_text()


def test_glass_sheet_preserves_actual_glass_thickness(tmp_path):
    _, pdf = save_and_read(tmp_path, takeoff_type="Glass", measurement_reference="hinge_top_edge",
                           glass_width="28 1/2 in", glass_height="61 in", glass_thickness="1/4 in")
    fields = pdf.get_fields()
    assert fields["diagram_glass_width"]["/V"] == "28 1/2 in"
    assert fields["diagram_glass_thickness"]["/V"] == "1/4 in"
    assert "diagram_hinge_top" not in fields
