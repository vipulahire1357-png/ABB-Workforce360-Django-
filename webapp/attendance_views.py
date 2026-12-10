"""HTTP endpoints for the Attendance Overview page (Associate Management → Attendance Overview).

Access follows the existing role model: Associate Management is ADMIN-only
(``/api/associates`` is ``@roles("ADMIN")``), so attendance is ADMIN-only too.
Responses never include contact numbers, emergency contacts or Aadhaar data.
"""

import csv
import io

from django.http import HttpResponse, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from backend.services import attendance as attendance_service
from backend.services.timezone import business_today, now_local
from webapp.views import api_error, database, roles


def _period(request, today):
    return attendance_service.resolve_period(request.GET.get("period"), request.GET.get("date"), today)


def _filters(request):
    return attendance_service.validate_filters(
        status=request.GET.get("status"),
        view=request.GET.get("view"),
        sort=request.GET.get("sort"),
        q=request.GET.get("q"),
    )


def _contractor(request):
    return (request.GET.get("contractor") or "").strip()[:120]


@never_cache
@require_GET
@roles("ADMIN")
def attendance_overview(request):
    today = business_today()
    try:
        period = _period(request, today)
    except attendance_service.AttendanceParameterError as exc:
        return api_error(str(exc), 422)
    db = database()
    try:
        payload = attendance_service.build_overview(db, period, today)
        payload["contractors"] = attendance_service.contractor_options(db)
        payload["generated_at"] = now_local().isoformat(timespec="seconds")
        return JsonResponse(payload)
    finally:
        db.close()


@never_cache
@require_GET
@roles("ADMIN")
def attendance_associates(request):
    today = business_today()
    try:
        period = _period(request, today)
        filters = _filters(request)
        page = int(request.GET.get("page", 1))
        page_size = int(request.GET.get("page_size", 25))
        if page < 1:
            raise attendance_service.AttendanceParameterError("Page must be at least 1.")
        if not 1 <= page_size <= attendance_service.MAX_PAGE_SIZE:
            raise attendance_service.AttendanceParameterError(
                f"Page size must be between 1 and {attendance_service.MAX_PAGE_SIZE}."
            )
    except attendance_service.AttendanceParameterError as exc:
        return api_error(str(exc), 422)
    except ValueError:
        return api_error("Invalid pagination", 422)
    db = database()
    try:
        payload = attendance_service.associate_attendance(
            db, period, today, filters=filters, contractor=_contractor(request), page=page, page_size=page_size
        )
        payload["generated_at"] = now_local().isoformat(timespec="seconds")
        return JsonResponse(payload)
    finally:
        db.close()


@never_cache
@require_GET
@roles("ADMIN")
def attendance_export(request):
    today = business_today()
    try:
        period = _period(request, today)
        filters = _filters(request)
        kind = (request.GET.get("kind") or "table").strip().lower()
        db = database()
        try:
            filename, rows = attendance_service.export_rows(
                db, period, today, filters=filters, contractor=_contractor(request), kind=kind
            )
        finally:
            db.close()
    except attendance_service.AttendanceParameterError as exc:
        return api_error(str(exc), 422)
    buffer = io.StringIO()
    buffer.write("\ufeff")  # UTF-8 BOM so Excel opens non-ASCII names correctly
    csv.writer(buffer).writerows(rows)
    response = HttpResponse(buffer.getvalue(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response["Cache-Control"] = "private, no-store"
    return response
