"""M1a acceptance checks. These inputs contain only fictional records."""

from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "data" / "synthetic"


@pytest.fixture(scope="module")
def order_loader():
    if not (ROOT / "referral_desk" / "orders.py").is_file():
        pytest.fail("Create referral_desk/orders.py and define load_order(path) first.", pytrace=False)
    from referral_desk.orders import load_order

    return load_order


def test_returns_the_order_as_a_dictionary(order_loader):
    order = order_loader(str(FIXTURES / "mri_order.json"))
    assert isinstance(order, dict)
    assert order == {
        "order_id": "DEMO-MRI-001",
        "patient_id": "DEMO-PATIENT-01",
        "member_id": "000742",
        "health_plan": "Demo Plan A",
        "ordering_provider": "Demo Clinician 01",
        "facility": "Demo Imaging Center 01",
        "exam": "MRI",
        "attachments": ["order"],
    }


def test_reads_the_supplied_file_and_preserves_an_absent_field(order_loader):
    order = order_loader(str(FIXTURES / "mri_order_no_facility.json"))
    assert isinstance(order, dict)
    assert "facility" not in order
    assert order == {
        "order_id": "DEMO-MRI-002",
        "patient_id": "DEMO-PATIENT-02",
        "member_id": "000851",
        "health_plan": "Demo Plan B",
        "ordering_provider": "Demo Clinician 02",
        "exam": "MRI",
        "attachments": ["order", "report"],
    }


def test_returns_data_without_printing_it(order_loader, capsys):
    order_loader(str(FIXTURES / "mri_order.json"))
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""
