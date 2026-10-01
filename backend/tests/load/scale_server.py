"""The Orbit backend for the scale test: demo live values (no Zabbix), but the data used per card and per site come from
the stored rows, as in Zabbix mode (tests/load/scale_seed.py writes 30 days of them). With the plain demo provider
those numbers are made up on the fly and the stored rows are never read.

    .\\.venv\\Scripts\\uvicorn.exe tests.load.scale_server:app --host 127.0.0.1 --port 8095
"""

from __future__ import annotations

from app.main import create_app
from app.providers.demo import DemoProvider


class StoredUsageDemo(DemoProvider):
    """Demo live values; any name but "demo" makes routers/usage.py and data_usage.attach_totals read stored rows."""

    name = "demo-stored"


app = create_app()
app.state.provider = StoredUsageDemo()
