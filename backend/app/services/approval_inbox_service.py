"""Approval Inbox (Phase 3): the proposals a signed-in user can see, grouped for the Approvals page.

Nothing here decides who approves what. The figures and breaches come from `_route_metrics`, the
open stage from `open_stage_by_version`, the assignee from `_assignee_resolver` and "awaiting me"
from `decide_problem`: the same functions the approval route and the decision endpoint use.

Performance: the list is built from a fixed number of queries (proposals with their relations,
latest snapshots, approvals, ceilings, stages, users, regions, the acting user's permissions),
however many proposals exist. The full route of one proposal is only built for the detail view
(GET /api/proposals/{id}/approval-route).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models.catalogue import PackVersion
from app.models.governance import User
from app.models.proposals import CalculationSnapshot, Proposal, ProposalCountry, ProposalLineItem, ProposalVersion
from app.services.notification_service import proposal_region, proposal_regions
from app.services.permission_service import user_permissions
from app.services.proposal_workflow_service import (
    ProposalWorkflowError,
    _active_workflow_stages,
    _assignee_display,
    _assignee_resolver,
    _discount_policy_values,
    _route_metrics,
    _stage_label,
    _stage_role_display,
    decide_problem,
    headed_regions,
    get_latest_version,
    latest_submissions,
    open_stage_by_version,
    recall_problem,
    submitter_id,
)

BUCKETS = ("awaiting_me", "in_progress", "completed", "all")
IN_PROGRESS_STATUSES = ("submitted",)
COMPLETED_STATUSES = ("approved", "rejected")
RECALLABLE_STATUSES = ("submitted", "rejected")
NO_STAGES_ISSUE = "No approval stages are configured (Admin → Approval Workflow)."


def _latest_snapshots(db: Session, version_ids: List[int]) -> Dict[int, CalculationSnapshot]:
    if not version_ids:
        return {}
    rows = db.execute(
        select(CalculationSnapshot)
        .where(CalculationSnapshot.proposal_version_id.in_(version_ids))
        .order_by(CalculationSnapshot.id)
    ).scalars().all()
    return {s.proposal_version_id: s for s in rows}  # ordered by id, so the latest wins


class _Viewer:
    """The acting user's data, loaded once for the whole list."""

    def __init__(self, db: Session, user_id: Optional[int]):
        self.user = db.get(User, user_id) if user_id is not None else None
        self.permissions = user_permissions(db, user_id) if self.user is not None else set()
        self.headed_regions = headed_regions(db, user_id) if self.user is not None else frozenset()

    def can_decide(self, approval, stage, region: Optional[str], submitted_by_user_id: Optional[int] = None) -> bool:
        if self.user is None or approval is None:
            return False
        return decide_problem(approval=approval, stage=stage, region=region, user=self.user,
                              permissions=self.permissions, role_codes=[], submitted_by_user_id=submitted_by_user_id,
                              headed_regions=self.headed_regions) is None


def list_inbox(db: Session, user_id: Optional[int]) -> Dict[str, Any]:
    proposals = db.execute(
        select(Proposal)
        .options(
            selectinload(Proposal.deal),
            selectinload(Proposal.customer),
            selectinload(Proposal.currency),
            selectinload(Proposal.created_by_user),
            selectinload(Proposal.countries).selectinload(ProposalCountry.country),
            selectinload(Proposal.versions).selectinload(ProposalVersion.line_items)
            .selectinload(ProposalLineItem.pack_version).selectinload(PackVersion.pack),
            selectinload(Proposal.versions).selectinload(ProposalVersion.line_items)
            .selectinload(ProposalLineItem.feature),
        )
        .order_by(Proposal.updated_at.desc(), Proposal.id.desc())
    ).scalars().all()

    versions: Dict[int, ProposalVersion] = {}
    for proposal in proposals:
        try:
            versions[proposal.id] = get_latest_version(proposal)
        except ProposalWorkflowError:
            continue  # a proposal without a version has no route to show

    version_ids = [v.id for v in versions.values()]
    snapshots = _latest_snapshots(db, version_ids)
    submissions = latest_submissions(db, list(versions))
    stages = _active_workflow_stages(db)
    open_stages = open_stage_by_version(
        db, [versions[p.id].id for p in proposals if p.id in versions and p.status in IN_PROGRESS_STATUSES], stages
    )
    ceilings = _discount_policy_values(db)
    from app.services.admin_service import approval_options

    test_effective = bool(approval_options(db).get("test_effective_discount", False))
    resolve_assignee = _assignee_resolver(db) if open_stages else None
    viewer = _Viewer(db, user_id)
    regions = proposal_regions(db, proposals)

    items = []
    for proposal in proposals:
        version = versions.get(proposal.id)
        if version is None:
            continue
        metrics = _route_metrics(proposal, version, db, snapshot=snapshots.get(version.id),
                                 ceilings=ceilings, test_effective=test_effective)
        region = regions[proposal.id]
        approval, stage = open_stages.get(version.id, (None, None))
        owner = proposal.created_by_user
        submitted_at = submissions.get(proposal.id, (None, None))[0]
        items.append({
            "proposal_id": proposal.id,
            "proposal_code": proposal.code,
            "deal_name": proposal.deal.name if proposal.deal else None,
            "company": proposal.customer.name if proposal.customer else None,
            "owner_name": owner.full_name if owner else None,
            "region": region,
            "status": proposal.status,
            "currency": metrics["currency"],
            "net_total": metrics["net_total"],
            "list_total": metrics["list_total"],
            "effective_discount_pct": metrics["effective_discount"],
            "breach_count": len(metrics["line_breaches"]) + len(metrics["proposal_breaches"]),
            "current_stage": (
                {
                    "stage_code": stage.stage_code,
                    "stage_label": _stage_label(stage),
                    "role_name": _stage_role_display(stage, region),
                    "assigned_user_name": _assignee_display(resolve_assignee(stage, region), stage, region),
                    "approval_id": approval.id,
                }
                if stage is not None
                else None
            ),
            "awaiting_me": stage is not None and viewer.can_decide(
                approval, stage, region, submitter_id(proposal, submissions)),
            "created_at": proposal.created_at.isoformat() if proposal.created_at else None,
            "submitted_at": submitted_at.isoformat() if submitted_at else None,
            "configuration_issues": ([] if stages else [NO_STAGES_ISSUE]) + metrics["configuration_issues"],
        })

    counts = {
        "awaiting_me": sum(1 for i in items if i["awaiting_me"]),
        "in_progress": sum(1 for i in items if i["status"] in IN_PROGRESS_STATUSES),
        "completed": sum(1 for i in items if i["status"] in COMPLETED_STATUSES),
        "all": len(items),
    }
    return {"items": items, "counts": counts}


def can_decide_stage(db: Session, proposal_id: int, user_id: Optional[int]) -> Dict[str, Any]:
    """For the detail view: the open stage, whether this user may decide it or recall the proposal (server truth).
    Does not build the full route (that is GET /approval-route)."""
    proposal = db.get(Proposal, proposal_id)
    if proposal is None:
        raise ProposalWorkflowError(f"Proposal {proposal_id} not found.")
    submissions = latest_submissions(db, [proposal_id])
    viewer = _Viewer(db, user_id)
    nothing_open = {
        "approval_id": None, "stage_label": None, "can_decide": False,
        "can_recall": proposal.status in RECALLABLE_STATUSES and "proposal.submit" in viewer.permissions
        and recall_problem(proposal, user_id, submissions) is None,
    }
    if proposal.status not in IN_PROGRESS_STATUSES:
        return nothing_open
    version = get_latest_version(proposal)
    approval, stage = open_stage_by_version(db, [version.id], _active_workflow_stages(db)).get(version.id, (None, None))
    if stage is None:
        return nothing_open
    region = proposal_region(proposal) if stage.routing == "regional" else None
    return {
        **nothing_open,
        "approval_id": approval.id,
        "stage_label": _stage_label(stage),
        "can_decide": viewer.can_decide(approval, stage, region, submitter_id(proposal, submissions)),
    }
