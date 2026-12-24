import calendar
import hashlib
import json
from datetime import datetime
from typing import Dict, Any, Tuple
import requests
from flask import current_app

from models import db, Project, UsageSnapshot, AIUsageLog, AppSetting, utcnow
from services.openrouter_client import fetch_openrouter_key_usage
from services.due_diligence_client import fetch_activity_report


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


def _period_bounds_iso(
    billing_month: str,
    start_date: str = None,
    end_date: str = None,
) -> Tuple[str, str, str, str]:
    """
    Resolve ISO timestamps & YYYY-MM-DD bounds for either a custom date range
    (start_date..end_date inclusive) or a full YYYY-MM billing month.
    """
    if start_date and end_date:
        s_day = start_date.strip()[:10]
        e_day = end_date.strip()[:10]
        return f"{s_day}T00:00:00Z", f"{e_day}T23:59:59Z", s_day, e_day

    year, month = map(int, billing_month.split("-"))
    last_day = calendar.monthrange(year, month)[1]
    s_day = f"{year:04d}-{month:02d}-01"
    e_day = f"{year:04d}-{month:02d}-{last_day:02d}"
    return f"{s_day}T00:00:00Z", f"{e_day}T23:59:59Z", s_day, e_day


class RailwayClient:
    """Queries Railway GraphQL API for monthly project usage, with deterministic Mock fallback."""

    def __init__(self, api_token: str = "", graphql_url: str = "https://backboard.railway.com/graphql/v2"):
        self.api_token = (api_token or "").lstrip("\ufeff").strip()
        self.graphql_url = graphql_url

    @property
    def is_mock(self) -> bool:
        return not bool(self.api_token)

    def fetch_project_usage(
        self,
        railway_project_id: str,
        billing_month: str,
        start_date: str = None,
        end_date: str = None,
    ) -> Dict[str, Any]:
        """Return Railway USD usage & resource breakdown for a billing month or custom date range."""
        start_iso, end_iso, s_day, e_day = _period_bounds_iso(billing_month, start_date, end_date)
        if self.is_mock:
            mock = self._generate_mock_usage(railway_project_id, billing_month)
            mock["period_start"] = s_day
            mock["period_end"] = e_day
            return mock

        headers = {
            "Authorization": f"Bearer {self.api_token}",
            "Content-Type": "application/json",
        }
        payload = {
            "query": RAILWAY_USAGE_QUERY,
            "variables": {
                "projectId": railway_project_id,
                "startDate": start_iso,
                "endDate": end_iso,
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
                "period_start": s_day,
                "period_end": e_day,
                "total_usd": round(total_usd, 4),
                "mode": "live",
                "breakdown": breakdown,
            }
        except Exception as exc:
            raise RuntimeError(
                f"Live Railway GraphQL query failed for project '{railway_project_id}': {exc}"
            ) from exc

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


def sync_project_snapshot(
    project: Project,
    billing_month: str,
    start_date: str = None,
    end_date: str = None,
) -> UsageSnapshot:
    """Fetch Railway usage + aggregate AI usage logs into a UsageSnapshot for a month or custom date range."""
    client = get_railway_client()
    _, _, req_start, req_end = _period_bounds_iso(billing_month, start_date, end_date)

    # Respect per-project Bill From Date (e.g., Due-Deligence paid through 13 Dec -> bills from 14 Dec,
    # while remaining projects bill from 01 Dec). Only applies when it falls inside [req_start, req_end].
    eff_start, eff_end = req_start, req_end
    proj_from = (project.bill_from_date or "").strip()[:10]
    if proj_from and len(proj_from) == 10 and req_start < proj_from <= req_end:
        eff_start = proj_from

    railway_data = client.fetch_project_usage(
        project.railway_project_id,
        billing_month,
        start_date=eff_start,
        end_date=eff_end,
    )
    railway_data["period_start"] = eff_start
    railway_data["period_end"] = eff_end

    # Aggregate AI usage logs (filtered by exact per-project date range)
    log_query = AIUsageLog.query.filter_by(
        project_id=project.id,
        is_reconciliation_adjustment=False,
    )
    dt_start = datetime.strptime(eff_start, "%Y-%m-%d")
    dt_end = datetime.strptime(eff_end, "%Y-%m-%d").replace(hour=23, minute=59, second=59)
    log_query = log_query.filter(AIUsageLog.created_at >= dt_start, AIUsageLog.created_at <= dt_end)
    logs = log_query.all()

    logged_ai_usd = round(sum(l.cost_usd for l in logs), 6)
    prompt_tokens = sum(l.prompt_tokens for l in logs)
    output_tokens = sum(l.output_tokens for l in logs)

    # Optional read-only OpenRouter key usage sync (if project has an OpenRouter API key configured)
    openrouter_info = None
    openrouter_usd = 0.0
    if (project.openrouter_api_key or "").strip():
        try:
            openrouter_info = fetch_openrouter_key_usage(project.openrouter_api_key)
            raw_or_usd = float(openrouter_info.get("usage_monthly_usd") or 0.0)
            or_overhead_pct = AppSetting.get_float(
                "OPENROUTER_RECHARGE_OVERHEAD_PCT",
                float(current_app.config.get("OPENROUTER_RECHARGE_OVERHEAD_PCT", 28.5)),
            )
            openrouter_usd = round(raw_or_usd * (1.0 + or_overhead_pct / 100.0), 6)
            openrouter_info["recharge_overhead_pct"] = round(or_overhead_pct, 2)
            openrouter_info["raw_monthly_usd"] = round(raw_or_usd, 6)
            openrouter_info["effective_monthly_usd"] = openrouter_usd
            railway_data["openrouter_usage"] = openrouter_info
        except Exception as exc:
            railway_data["openrouter_error"] = str(exc)

    # Optional read-only activity report sync (Due Diligence cases/pages or GST scanned pages)
    if (project.activity_report_url or "").strip():
        try:
            railway_data["activity_report"] = fetch_activity_report(
                project.activity_report_url,
                start_date=eff_start,
                end_date=eff_end,
            )
        except Exception as exc:
            railway_data["activity_report_error"] = str(exc)

    effective_logged_ai_usd = max(logged_ai_usd, openrouter_usd)

    snapshot = UsageSnapshot.query.filter_by(
        project_id=project.id,
        billing_month=billing_month,
    ).first()

    if snapshot is None:
        snapshot = UsageSnapshot(project_id=project.id, billing_month=billing_month)
        db.session.add(snapshot)

    snapshot.railway_usd = round(float(railway_data["total_usd"]), 4)
    snapshot.ai_studio_logged_usd = round(effective_logged_ai_usd, 4)
    snapshot.total_prompt_tokens = prompt_tokens
    snapshot.total_output_tokens = output_tokens

    # Preserve manual reconciliation override if previously set
    if snapshot.ai_studio_manual_usd is not None:
        snapshot.ai_adjustment_usd = round(snapshot.ai_studio_manual_usd - effective_logged_ai_usd, 4)
        snapshot.ai_studio_usd = round(snapshot.ai_studio_manual_usd, 4)
    else:
        snapshot.ai_adjustment_usd = 0.0
        snapshot.ai_studio_usd = round(effective_logged_ai_usd, 4)

    snapshot.source_mode = railway_data.get("mode", "mock")
    snapshot.raw_railway_json = json.dumps(railway_data)
    snapshot.synced_at = utcnow()
    return snapshot


def sync_all_projects_usage(
    billing_month: str,
    start_date: str = None,
    end_date: str = None,
) -> Dict[str, Any]:
    """Sync all active projects for the given YYYY-MM billing month or custom date range."""
    projects = Project.query.filter_by(is_active=True).all()
    synced = []
    for project in projects:
        snap = sync_project_snapshot(project, billing_month, start_date=start_date, end_date=end_date)
        synced.append(snap)
    db.session.commit()
    _, _, s_day, e_day = _period_bounds_iso(billing_month, start_date, end_date)
    return {
        "billing_month": billing_month,
        "period_start": s_day,
        "period_end": e_day,
        "projects_synced": len(synced),
        "mode": "mock" if get_railway_client().is_mock else "live",
        "total_railway_usd": round(sum(s.railway_usd for s in synced), 4),
        "total_ai_usd": round(sum(s.ai_studio_usd for s in synced), 4),
    }
