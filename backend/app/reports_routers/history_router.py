"""Generated-reports history router — list/get/delete/bulk-delete/pdf.

Split from routers.reports_crud_router (file-size cap). Routes, decorators,
dependencies, and error paths are unchanged; only the module moved.
"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import and_, delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.auth.dependencies import get_current_user, require_permission, Perm
from app.database import get_db, get_read_db
from app.models import Report, User
from app.services.reports.report_access import report_to_dict
from app.reports_routers._shared import (
    BulkDeleteRequest,
    _get_accessible_report,
    _resolve_report_user_id,
)

router = APIRouter(prefix="/api/reports", tags=["reports"])


@router.get("/history")
async def list_reports(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    schedule_id: Optional[int] = Query(None),
    account_id: Optional[int] = Query(None, description="Filter by account ID"),
    db: AsyncSession = Depends(get_read_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """List generated reports (paginated), optionally filtered by account."""
    uid = await _resolve_report_user_id(db, current_user.id, account_id)
    filters = [Report.user_id == uid]
    if schedule_id:
        filters.append(Report.schedule_id == schedule_id)
    if account_id:
        filters.append(Report.account_id == account_id)

    # Get total count
    from sqlalchemy import func
    count_result = await db.execute(
        select(func.count(Report.id)).where(and_(*filters))
    )
    total = count_result.scalar()

    # Get page (eager-load schedule for name)
    result = await db.execute(
        select(Report)
        .where(and_(*filters))
        .options(selectinload(Report.schedule))
        .order_by(Report.created_at.desc())
        .offset(offset)
        .limit(limit)
    )
    reports = result.scalars().all()

    return {
        "total": total,
        "reports": [report_to_dict(r) for r in reports],
    }


@router.get("/{report_id}")
async def get_report(
    report_id: int,
    db: AsyncSession = Depends(get_read_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Get a single report with HTML content for in-app viewing."""
    report = await _get_accessible_report(db, report_id, current_user.id)
    return report_to_dict(report, include_html=True)


@router.delete("/{report_id}")
async def delete_report(
    report_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.REPORTS_DELETE)),
) -> dict:
    """Delete a report from history."""
    result = await db.execute(
        select(Report).where(
            Report.id == report_id,
            Report.user_id == current_user.id,
        )
    )
    report = result.scalar_one_or_none()
    if not report:
        raise HTTPException(status_code=404, detail="Report not found")

    await db.delete(report)
    await db.commit()
    return {"detail": "Report deleted"}


@router.post("/bulk-delete")
async def bulk_delete_reports(
    body: BulkDeleteRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.REPORTS_DELETE)),
    # Plain default (not Query) so direct callers/tests get None; FastAPI
    # still exposes it as an optional query parameter.
    account_id: Optional[int] = None,
) -> dict:
    """Delete multiple reports at once.

    Always scoped to the requesting user; when the request carries an
    account_id, also scoped to that account — IDs belonging to another
    user or account are never deletable through this endpoint.
    """
    filters = [
        Report.id.in_(body.report_ids),
        Report.user_id == current_user.id,
    ]
    if account_id is not None:
        filters.append(Report.account_id == account_id)
    # Use bulk DELETE instead of individual db.delete() per report
    del_result = await db.execute(delete(Report).where(*filters))
    deleted_count = del_result.rowcount
    if deleted_count == 0:
        raise HTTPException(status_code=404, detail="No matching reports found")
    await db.commit()
    return {"deleted": deleted_count}


@router.get("/{report_id}/pdf")
async def download_report_pdf(
    report_id: int,
    db: AsyncSession = Depends(get_read_db),
    current_user: User = Depends(get_current_user),
):
    """Download a report as PDF. Any member with read access to the account can download."""
    report = await _get_accessible_report(db, report_id, current_user.id)

    if not report.pdf_content:
        raise HTTPException(status_code=404, detail="PDF not available for this report")

    period_str = ""
    if report.period_end:
        period_str = report.period_end.strftime("%Y-%m-%d")
    filename = f"report_{period_str}_{report.periodicity}.pdf"

    return Response(
        content=report.pdf_content,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
