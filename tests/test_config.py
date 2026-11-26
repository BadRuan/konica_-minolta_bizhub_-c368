# tests/test_config.py
from pathlib import Path

from app.config import Settings


def test_settings_defaults():
    s = Settings()
    assert s.printer_uri == "ipp://192.168.10.86:631"
    assert s.printer_name == "KONICA MINOLTA bizhub C368"
    assert s.lpr_host == "192.168.10.86"
    assert s.lpr_port == 515
    assert s.data_dir == Path("/data")
    assert s.host == "0.0.0.0"
    assert s.port == 8088
    assert s.convert_timeout == 120
    assert s.max_upload_mb == 100
    assert s.print_format == "pdf"
