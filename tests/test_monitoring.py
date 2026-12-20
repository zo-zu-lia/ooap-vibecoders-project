from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from app import clamav, observability


def test_loaded_signature_boundary_and_invalid_response(monkeypatch):
    stamp = datetime(2026, 12, 22, 6, 27, 30, tzinfo=timezone.utc).timestamp()
    scanner = MagicMock()
    reader = scanner.__enter__.return_value.makefile.return_value.__enter__.return_value
    reader.read.return_value = b"ClamAV 1.5.4/28219/Tue Dec 22 06:27:30 2026\0"
    monkeypatch.setattr(clamav, "connect", lambda timeout: scanner)
    monkeypatch.setattr(clamav.time, "time", lambda: stamp + 172799)
    assert clamav.database_timestamp() == stamp
    clamav.require_fresh_database()
    monkeypatch.setattr(clamav.time, "time", lambda: stamp + 172800)
    with pytest.raises(clamav.ScannerUnavailable):
        clamav.require_fresh_database()
    # The age comparison must use the clock after the VERSION round trip.
    with monkeypatch.context() as ctx:
        ticks = iter([stamp + 172799, stamp + 172800])
        ctx.setattr(clamav.time, "time", lambda: next(ticks))
        with pytest.raises(clamav.ScannerUnavailable):
            clamav.require_fresh_database()
    for reply in [b"", b"ClamAV 1.5.4\0", b"ClamAV 1/2/Thu Dec 31 06:27:30 2026\0"]:
        reader.read.return_value = reply
        with pytest.raises(clamav.ScannerUnavailable):
            clamav.require_fresh_database()


def test_product_traffic_excludes_health_polling_and_anonymous(monkeypatch):
    monkeypatch.setattr(observability, "_product_requests", 0)
    for route in ("/health/ready", "/metrics", "/uploads/{id}", "/analytics", "/auth/session"):
        observability.observe_product_request(route, "GET", True)
    observability.observe_product_request("/search", "GET", False)
    assert observability._product_requests == 0
    for path, method in [("/items","GET"),("/search","GET"),("/download-link","GET"),
                         ("/uploads","POST"),("/share-links/resolve","POST")]:
        observability.observe_product_request(path, method, True)
    assert observability._product_requests == 5


@pytest.mark.parametrize("day,hour,minute,expected", [
    (22,9,29,False), (22,9,30,True), (22,17,59,True), (22,18,0,False), (26,12,0,False)
])
def test_traffic_hours(day,hour,minute,expected):
    assert observability.traffic_window(datetime(2026,12,day,hour,minute)) is expected
