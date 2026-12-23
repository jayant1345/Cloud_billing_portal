import calendar
import hashlib
import json
from datetime import datetime
from typing import Dict, Any, Tuple
import requests
from flask import current_app

from models import db, Project, UsageSnapshot, AIUsageLog, utcnow


RAILWAY_USAGE_QUERY = """
query ProjectMonthlyUsage($projectId: String!, $startDate: DateTime!, $endDate: DateTime!) {
  usage(
    projectId: $projectId
    startDate: $startDate
    endDate: $endDate
    measurements: [CPU_USAGE, MEMORY_USAGE_GB, NETWORK_TX_GB, DISK_USAGE_GB, BACKUP_USAGE_GB]
  ) {
    measurement
    value
  }
}
"""

# Official Railway per-unit usage rates (43,200 minutes = 30-day month)
# CPU: $20/vCPU-mo, Memory: $10/GB-mo, Volume/Disk: $0.15/GB-mo, Backup: $0.15/GB-mo, Egress: $0.05/GB
RAILWAY_RATES_USD = {
    "CPU_USAGE": 20.0 / 43200.0,         # ~$0.00046296 per vCPU-minute
    "MEMORY_USAGE_GB": 10.0 / 43200.0,   # ~$0.00023148 per GB-minute
    "NETWORK_TX_GB": 0.05,               # $0.05 per GB egress
    "DISK_USAGE_GB": 0.15 / 43200.0,     # ~$0.00000347 per GB-minute (volume)
    "BACKUP_USAGE_GB": 0.15 / 43200.0,   # ~$0.00000347 per GB-minute (backups)
}


def _month_bounds_iso(billing_month: str) -> Tuple[str, str]:
    year, month = map(int, billing_month.split("-"))
    last_day = calendar.monthrange(year, month)[1]
    start_iso = f"{year:04d}-{month:02d}-01T00:00:00Z"
    end_iso = f"{year:04d}-{month:02d}-{last_day:02d}T23:59:59Z"
    return start_iso, end_iso


class RailwayClient:
    """Queries Railway GraphQL API for monthly project usage, with deterministic Mock fallback."""

    def __init__(self, api_token: str = "", graphql_url: str = "https://backboard.railway.com/graphql/v2"):
        self.api_token = (api_token or "").strip()
        self.graphql_url = graphql_url

    @property
    def is_mock(self) -> bool:
        return not bool(self.api_token)

    def fetch_project_usage(self, railway_project_id: str, billing_month: str) -> Dict[str, Any]:
        """Return monthly Railway USD usage & resource breakdown for a project."""
        if self.is_mock:
            return self._generate_mock_usage(railway_project_id, billing_month)

        start_date, end_date = _month_bounds_iso(billing_month)
        headers = {
            "Authorization": f"Bearer {self.api_token}",
            "Content-Type": "application/json",
        }
        payload = {
            "query": RAILWAY_USAGE_QUERY,
            "variables": {
                "projectId": railway_project_id,
                "startDate": start_date,
                "endDate": end_date,
            },
        }
        try:
            resp = requests.post(self.graphql_url, headers=headers, json=payload, timeout=15)
            resp.raise_for_status()
            body = resp.json()
            if "errors" in body and body["errors"]:
                raise RuntimeError(body["errors"][0].get("message", "Railway GraphQL error"))

            measurements = body.get("data", {}).get("usage", []) or []
            breakdown = {}
            total_usd = 0.0
            for item in measurements:
                m_key = item.get("measurement", "UNKNOWN")
                val = float(item.get("value") or 0.0)
                unit_rate = RAILWAY_RATES_USD.get(m_key, 0.0)
                cost = round(val * unit_rate, 4)
                breakdown[m_key] = {"value": round(val, 4), "cost_usd": cost}
                total_usd += cost

            return {
                "railway_project_id": railway_project_id,
                "billing_month": billing_month,
                "total_usd": round(total_usd, 4),
                "mode": "live",
                "breakdown": breakdown,
            }
        except Exception as exc:
            # Graceful fallback so UI remains operational while surfacing the live error
            mock = self._generate_mock_usage(railway_project_id, billing_month)
            mock["live_error"] = str(exc)
            return mock

    def _generate_mock_usage(self, railway_project_id: str, billing_month: str) -> Dict[str, Any]:
        """Deterministic, realistic mock infrastructure spend per project & month."""
        seed_bytes = hashlib.sha256(f"{railway_project_id}:{billing_month}".encode("utf-8")).digest()
        n1 = int.from_bytes(seed_bytes[0:2], "big") / 65535.0
        n2 = int.from_bytes(seed_bytes[2:4], "big") / 65535.0
        n3 = int.from_bytes(seed_bytes[4:6], "big") / 65535.0
        n4 = int.from_bytes(seed_bytes[6:8], "big") / 65535.0

        cpu_usd = round(14.50 + n1 * 48.0, 2)
        mem_usd = round(9.20 + n2 * 31.5, 2)
        net_usd = round(3.10 + n3 * 14.8, 2)
        disk_usd = round(2.50 + n4 * 9.5, 2)
        total_usd = round(cpu_usd + mem_usd + net_usd + disk_usd, 2)

        return {
            "railway_project_id": railway_project_id,
            "billing_month": billing_month,
            "total_usd": total_usd,
            "mode": "mock",
            "breakdown": {
                "CPU_USAGE": {"label": "Compute (vCPU)", "cost_usd": cpu_usd},
                "MEMORY_USAGE_GB": {"label": "Memory (RAM)", "cost_usd": mem_usd},
                "NETWORK_TX_GB": {"label": "Network Egress", "cost_usd": net_usd},
                "DISK_USAGE_GB": {"label": "Persistent Volumes", "cost_usd": disk_usd},
            },
        }


def get_railway_client() -> RailwayClient:
    token = current_app.config.get("RAILWAY_API_TOKEN", "")
    url = current_app.config.get("RAILWAY_GRAPHQL_URL", "https://backboard.railway.com/graphql/v2")
    return RailwayClient(api_token=token, graphql_url=url)


def sync_project_snapshot(project: Project, billing_month: str) -> UsageSnapshot:
    """Fetch Railway usage + aggregate AI usage logs into a UsageSnapshot for a project/month."""
    client = get_railway_client()
    railway_data = client.fetch_project_usage(project.railway_project_id, billing_month)

    # Aggregate AI usage logs (non-adjustment logs)
    logs = AIUsageLog.query.filter_by(
        project_id=project.id,
        billing_month=billing_month,
        is_reconciliation_adjustment=False,
    ).all()

    logged_ai_usd = round(sum(l.cost_usd for l in logs), 6)
    prompt_tokens = sum(l.prompt_tokens for l in logs)
    output_tokens = sum(l.output_tokens for l in logs)

    snapshot = UsageSnapshot.query.filter_by(
        project_id=project.id,
        billing_month=billing_month,
    ).first()

    if snapshot is None:
        snapshot = UsageSnapshot(project_id=project.id, billing_month=billing_month)
        db.session.add(snapshot)

    snapshot.railway_usd = round(float(railway_data["total_usd"]), 4)
    snapshot.ai_studio_logged_usd = round(logged_ai_usd, 4)
    snapshot.total_prompt_tokens = prompt_tokens
    snapshot.total_output_tokens = output_tokens

    # Preserve manual reconciliation override if previously set
    if snapshot.ai_studio_manual_usd is not None:
        snapshot.ai_adjustment_usd = round(snapshot.ai_studio_manual_usd - logged_ai_usd, 4)
        snapshot.ai_studio_usd = round(snapshot.ai_studio_manual_usd, 4)
    else:
        snapshot.ai_adjustment_usd = 0.0
        snapshot.ai_studio_usd = round(logged_ai_usd, 4)

    snapshot.source_mode = railway_data.get("mode", "mock")
    snapshot.raw_railway_json = json.dumps(railway_data)
    snapshot.synced_at = utcnow()
    return snapshot


def sync_all_projects_usage(billing_month: str) -> Dict[str, Any]:
    """Sync all active projects for the given YYYY-MM billing month."""
    projects = Project.query.filter_by(is_active=True).all()
    synced = []
    for project in projects:
        snap = sync_project_snapshot(project, billing_month)
        synced.append(snap)
    db.session.commit()
    return {
        "billing_month": billing_month,
        "projects_synced": len(synced),
        "mode": "mock" if get_railway_client().is_mock else "live",
        "total_railway_usd": round(sum(s.railway_usd for s in synced), 4),
        "total_ai_usd": round(sum(s.ai_studio_usd for s in synced), 4),
    }
