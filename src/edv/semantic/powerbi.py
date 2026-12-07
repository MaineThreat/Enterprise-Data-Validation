"""Where Power BI results come from.

* ``LocalEngine``: evaluates the DAX queries with ``edv.semantic.dax`` against Gold. Used in CI (no tenant needed).
* ``ExportFile``: reads a saved executeQueries response (from the REST API, DAX Studio or a pipeline export), so a
  report's numbers can be validated offline.
* ``ExecuteQueriesClient``: calls the Power BI REST API ``POST /v1.0/myorg/datasets/{id}/executeQueries`` with a
  bearer token from ``PBI_ACCESS_TOKEN``. Not exercised in CI here: no tenant is available. Its request and response
  handling are unit-tested with a stubbed transport.

All three return the same shape, so ``edv.validate.bi`` compares any of them with the source control totals.
"""

from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path

from edv.semantic import dax

QUERIES = {
    "by_region": 'EVALUATE SUMMARIZECOLUMNS(dim_customer[region], "Net Revenue", [Net Revenue], '
                 '"Gross Revenue", [Gross Revenue], "Order Count", [Order Count], '
                 '"Cancelled Orders", [Cancelled Orders], "Active Customers", [Active Customers])',
    "totals": 'EVALUATE ROW("Net Revenue", [Net Revenue], "Gross Revenue", [Gross Revenue], '
              '"Order Count", [Order Count], "Cancelled Orders", [Cancelled Orders], '
              '"Cancellation Rate", [Cancellation Rate], "Active Customers", [Active Customers], '
              '"Average Order Value", [Average Order Value])',
}


def rows_of(response: dict) -> list[dict]:
    return response["results"][0]["tables"][0]["rows"]


class LocalEngine:
    name = "local DAX evaluator over Gold"

    def __init__(self, con):
        self.con = con

    def query(self, dax_query: str) -> dict:
        return dax.run_query(self.con, dax_query)


class ExportFile:
    name = "saved executeQueries export"

    def __init__(self, directory: Path):
        self.dir = Path(directory)

    def query(self, dax_query: str) -> dict:
        key = next(k for k, v in QUERIES.items() if v == dax_query)
        return json.loads((self.dir / f"{key}.json").read_text())


class ExecuteQueriesClient:
    name = "Power BI REST executeQueries"
    URL = "https://api.powerbi.com/v1.0/myorg/datasets/{dataset}/executeQueries"

    def __init__(self, dataset_id: str, token: str | None = None, opener=None):
        self.dataset_id = dataset_id
        self.token = token or os.environ.get("PBI_ACCESS_TOKEN")
        self.opener = opener or urllib.request.urlopen
        if not self.token:
            raise RuntimeError("PBI_ACCESS_TOKEN is not set")

    def request(self, dax_query: str) -> urllib.request.Request:
        body = json.dumps({"queries": [{"query": dax_query}], "serializerSettings": {"includeNulls": True}}).encode()
        return urllib.request.Request(self.URL.format(dataset=self.dataset_id), data=body, method="POST",
                                      headers={"Authorization": f"Bearer {self.token}",
                                               "Content-Type": "application/json"})

    def query(self, dax_query: str) -> dict:
        with self.opener(self.request(dax_query), timeout=60) as resp:  # nosec B310 - fixed https URL
            data = json.loads(resp.read())
        if "error" in data or "results" not in data:
            raise RuntimeError(f"executeQueries failed: {data.get('error')}")
        return data


def save_export(engine, directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for key, q in QUERIES.items():
        (directory / f"{key}.json").write_text(json.dumps(engine.query(q), indent=1, sort_keys=True))
