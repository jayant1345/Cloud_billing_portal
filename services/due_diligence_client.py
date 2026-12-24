"""
Read-only Due Diligence Activity Report client for CloudBill Portal.
Fetches exact IST date-wise Case Creation, Certified Reports, AI-Scanned Cases,
and AI-Scanned Pages for any custom date range from a project's billing-metrics endpoint.
"""
from typing import Dict, Any, Optional
import requests
from flask import current_app


def fetch_activity_report(
    endpoint_url: str,
    start_date: str,
    end_date: str,
    baseline_date: str = "2026-11-16",
    api_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Call read-only GET billing-metrics endpoint and return parsed JSON report."""
    url = (endpoint_url or "").strip()
    if not url:
        return {}

    key = (api_key or current_app.config.get("INGEST_API_KEY", "")).strip()
    resp = requests.get(
        url,
        params={
            "start_date": start_date[:10],
            "end_date": end_date[:10],
            "baseline_date": baseline_date[:10],
        },
        headers={"X-Billing-Key": key},
        timeout=15,
    )
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, dict) or "summary" not in data:
        raise RuntimeError("Unexpected response format from activity report endpoint.")
    return data
