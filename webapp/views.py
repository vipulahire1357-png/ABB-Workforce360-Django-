"""Django presentation and HTTP layer over the Workforce360 domain services.

The existing SQLAlchemy schema is intentionally retained in place so this web
layer can use the current local database and records without a lossy conversion.
"""

import json
import logging
import re
from calendar import monthrange
from datetime import date, datetime, time, timedelta
from functools import wraps
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, InvalidHashError, VerificationError
from django.http import FileResponse, HttpResponse, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_POST, require_http_methods
from sqlalchemy import and_, case, func, or_, select, union

from backend import db as legacy_db
from backend.config import settings as app_settings
from backend.models import (
    Admin,
    Associate,
    Visitor,
    GateTransaction,
    CanteenTransaction,
    Sequence,
    AssociateQrCredentialEvent,
)
from webapp.forms import AssociateRegistrationForm, VisitorRegistrationForm, AssociateStatusForm
from backend.services.identity import (
    new_associate_id,
    encrypt_aadhaar,
    issue_associate_qr_token,
    decrypt_aadhaar,
    decrypt_associate_qr_token,
    unknown_qr_reference,
)
from backend.services.aadhaar import has_duplicate_aadhaar, AadhaarVerificationError
from backend.services.photos import MAX_BYTES, validate_photo
from backend.services import gate as gate_service, canteen as canteen_service
from backend.services.visitors import register_visitor, expire_stale_visitors, serialize_visitor
from backend.services.cards import card_pdf, CardAssetError
from backend.services.visitor_cards import visitor_card_pdf
from backend.services.timezone import business_today, hour_label, now_local, site_tz, today_local
from sqlalchemy import update
from backend.services.login_throttle import retry_after_seconds, record_failure, clear_user_failures

hasher = PasswordHasher()
logger = logging.getLogger(__name__)
DUMMY_PASSWORD_HASH = hasher.hash("invalid-account-placeholder")


def api_error(message, status=400):
    return JsonResponse({"detail": message}, status=status)


def parse_body(request):
    if request.content_type and "application/json" in request.content_type:
        try:
            body = json.loads(request.body or b"{}")
            return body if isinstance(body, dict) else None
        except (ValueError, UnicodeDecodeError):
            return None
    return request.POST


def signed_in(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        user = request.session.get("operator")
        if not user:
            return api_error("Authentication required", 401)
        request.operator = user
        return view(request, *args, **kwargs)

    return wrapped


def roles(*allowed):
    def decorate(view):
        @wraps(view)
        @signed_in
        def wrapped(request, *args, **kwargs):
            if request.operator.get("role") not in allowed:
                logger.warning(
                    "Authorization denied for role=%s operation=%s",
                    request.operator.get("role", "unknown"),
                    view.__name__,
                )
                return api_error("Access denied for this role", 403)
            return view(request, *args, **kwargs)

        return wrapped

    return decorate


def database():
    return legacy_db.SessionLocal()


class TransactionDateFilterError(ValueError):
    """An invalid or incomplete transaction date-filter selection."""


def _transaction_date_bounds(params, *, legacy_date_param=None, default_today=False, today=None):
    """Return inclusive local-date bounds for scanner/history/report requests."""
    if params.get("today_only") == "1":
        target = today or today_local()
        return target, target

    mode = (params.get("date_mode") or "").strip().lower()
    today = today or today_local()

    def parse_date(param, label):
        raw = params.get(param, "").strip()
        if not raw:
            raise TransactionDateFilterError(f"Select a {label} date.")
        try:
            return date.fromisoformat(raw)
        except ValueError as exc:
            raise TransactionDateFilterError(f"Enter a valid {label} date.") from exc

    if mode == "today":
        return today, today
    if mode == "yesterday":
        yesterday = today - timedelta(days=1)
        return yesterday, yesterday
    if mode == "custom_range":
        start = parse_date("start_date", "start")
        end = parse_date("end_date", "end")
        if end < start:
            raise TransactionDateFilterError("End Date must be the same as or later than Start Date.")
        return start, end
    if mode == "day":
        selected = parse_date("selected_date", "selected")
        return selected, selected
    if mode == "month":
        try:
            year = int(params.get("year", ""))
            month = int(params.get("month", ""))
            if not 1 <= year <= 9999 or not 1 <= month <= 12:
                raise ValueError
        except (TypeError, ValueError) as exc:
            raise TransactionDateFilterError("Select a valid month and year.") from exc
        start = date(year, month, 1)
        end = date(year, month, monthrange(year, month)[1])
        return start, end
    if mode:
        raise TransactionDateFilterError("Select a valid date filter option.")

    if legacy_date_param and params.get(legacy_date_param):
        selected = parse_date(legacy_date_param, "selected")
        return selected, selected
    if default_today or params.get("default_today") == "1":
        return today, today
    return None


def _filter_transaction_dates(stmt, date_column, bounds):
    if bounds is None:
        return stmt
    start, end = bounds
    return stmt.where(date_column >= start, date_column <= end)


def _filter_gate_transaction_dates(stmt, params, bounds, *, legacy_date_param, default_today=False):
    """Filter modern gate date modes by local scan date; retain legacy event-date queries."""
    if bounds is None:
        return stmt
    mode = (params.get("date_mode") or "").strip().lower()
    has_legacy_date = bool(legacy_date_param and params.get(legacy_date_param))
    calendar_scan_date = (
        params.get("today_only") == "1"
        or bool(mode)
        or (not has_legacy_date and (default_today or params.get("default_today") == "1"))
    )
    if not calendar_scan_date:
        return _filter_transaction_dates(stmt, GateTransaction.event_date, bounds)
    start, end = bounds
    local_start = datetime.combine(start, time.min, tzinfo=site_tz())
    local_end = datetime.combine(end + timedelta(days=1), time.min, tzinfo=site_tz())
    return stmt.where(GateTransaction.scan_timestamp >= local_start, GateTransaction.scan_timestamp < local_end)


def _current_associate_ids_for(db, person_ids):
    """Map retired transaction IDs to the current ID for their same associate row."""
    if not person_ids:
        return {}
    rows = db.execute(
        select(AssociateQrCredentialEvent.previous_associate_id, Associate.associate_id)
        .join(Associate, Associate.id == AssociateQrCredentialEvent.associate_id)
        .where(AssociateQrCredentialEvent.previous_associate_id.in_(person_ids))
    ).all()
    return {old_id: current_id for old_id, current_id in rows}


def _associate_identity_ids_for_public_id(db, public_id):
    """Resolve a current or retired WFQ ID to IDs used by transaction history."""
    associate = db.scalar(select(Associate).where(Associate.associate_id == public_id))
    if associate is None:
        associate_pk = db.scalar(
            select(AssociateQrCredentialEvent.associate_id)
            .where(AssociateQrCredentialEvent.previous_associate_id == public_id)
            .limit(1)
        )
        if associate_pk is not None:
            associate = db.get(Associate, associate_pk)
    if associate is None:
        return None
    retired_ids = db.scalars(
        select(AssociateQrCredentialEvent.previous_associate_id).where(
            AssociateQrCredentialEvent.associate_id == associate.id,
            AssociateQrCredentialEvent.previous_associate_id.is_not(None),
        )
    ).all()
    return {associate.associate_id, *retired_ids}


def _new_available_associate_id(db, associate_no, aadhaar, *, generation=None):
    """Use the normal HMAC ID generator while reserving all prior identifiers."""
    for attempt in range(32):
        generation_salt = None if generation is None and attempt == 0 else (generation or 0) + attempt
        candidate = new_associate_id(associate_no, aadhaar, generation=generation_salt)
        in_use = db.scalar(select(Associate.id).where(Associate.associate_id == candidate))
        retired = db.scalar(
            select(AssociateQrCredentialEvent.id).where(
                AssociateQrCredentialEvent.previous_associate_id == candidate,
            )
        )
        if not in_use and not retired:
            return candidate
    raise RuntimeError("Could not generate an unused Associate ID")


def login_failure_response(username, remote_addr, *, event="Authentication failed"):
    retry_after = record_failure(username, remote_addr)
    logger.warning(event)
    response = api_error(
        "Too many failed login attempts. Try again later." if retry_after else "Invalid username or password",
        429 if retry_after else 401,
    )
    if retry_after:
        response["Retry-After"] = str(retry_after)
    return response


def serialize_associate(associate, *, include_sensitive=True):
    data = {
        "associate_id": associate.associate_id,
        "associate_no": associate.associate_no,
        "name": associate.name,
        "status": associate.status,
        # Backward-compatible aliases
        "worker_id": associate.associate_id,
        "worker_no": associate.associate_no,
    }
    if include_sensitive:
        data.update(
            {
                "contractor_name": associate.contractor_name,
                "joining_date": associate.joining_date.isoformat(),
                "contact_no": associate.contact_no,
                "emergency_contact": associate.emergency_contact,
                "aadhaar_masked": f"XXXX XXXX {associate.aadhaar_last4}",
                "photo_url": f"/api/associates/{associate.associate_id}/photo",
            }
        )
    return data


def serialize_gate(row, name=None, photo_url=None):
    unknown = row.person_type == "UNKNOWN"
    qr_reference = row.qr_code_scanned
    person_id = row.person_id
    if unknown:
        qr_reference = unknown_qr_reference(qr_reference or "")
        person_id = unknown_qr_reference(person_id or "")
    elif qr_reference and (
        re.match(r"^WFQR[1-9][0-9]*-", qr_reference, re.I)
        or qr_reference not in {person_id, "SYSTEM-EXIT"}
    ):
        qr_reference = unknown_qr_reference(qr_reference)
    if person_id and re.match(r"^WFQR[1-9][0-9]*-", person_id, re.I):
        person_id = unknown_qr_reference(person_id)
    return {
        "id": row.id,
        "event_date": row.event_date.isoformat(),
        "scan_timestamp": row.scan_timestamp.isoformat() if row.scan_timestamp else None,
        "person_id": person_id,
        "person_type": row.person_type,
        "event_type": row.event_type,
        "qr_code_scanned": qr_reference,
        "validation_result": row.validation_result,
        "rejection_reason": row.rejection_reason,
        "operator_id": row.operator_id,
        "name": name,
        "photo_url": photo_url,
        "remark": row.remark,
    }


def serialize_canteen(row, name=None, photo_url=None):
    return {
        "id": row.id,
        "person_id": unknown_qr_reference(row.person_id or "")
        if row.person_type == "UNKNOWN" or re.match(r"^WFQR[1-9][0-9]*-", row.person_id or "", re.I)
        else row.person_id,
        "person_type": row.person_type,
        "business_date": row.business_date.isoformat(),
        "scan_timestamp": row.scan_timestamp.isoformat() if row.scan_timestamp else None,
        "gate_entry_id": row.gate_entry_id,
        "operator_id": row.operator_id,
        "scan_result": row.scan_result,
        "rejection_reason": row.rejection_reason,
        "meal_type": row.meal_type,
        "person_name": row.person_name,
        "name": name,
        "photo_url": photo_url,
    }


def _resolve_person_details(db, rows_with_person_id, id_attr="person_id"):
    """Look up name and photo_url for a list of transaction rows."""
    ids = {getattr(r, id_attr) for r in rows_with_person_id}
    person_map = {}
    if ids:
        associates = db.scalars(select(Associate).where(Associate.associate_id.in_(ids))).all()
        for a in associates:
            person_map[a.associate_id] = (a.name, f"/api/associates/{a.associate_id}/photo")
        unresolved_ids = ids - set(person_map.keys())
        if unresolved_ids:
            retired_associates = db.execute(
                select(AssociateQrCredentialEvent.previous_associate_id, Associate)
                .join(Associate, Associate.id == AssociateQrCredentialEvent.associate_id)
                .where(AssociateQrCredentialEvent.previous_associate_id.in_(unresolved_ids))
            ).all()
            for retired_id, associate in retired_associates:
                person_map[retired_id] = (
                    associate.name,
                    f"/api/associates/{associate.associate_id}/photo",
                )
        visitor_ids = ids - set(person_map.keys())
        if visitor_ids:
            visitors_found = db.scalars(select(Visitor).where(Visitor.visitor_id.in_(visitor_ids))).all()
            for v in visitors_found:
                photo = f"/api/visitors/{v.visitor_id}/photo" if v.photo_path else None
                person_map[v.visitor_id] = (v.name, photo)
    return person_map


def _latest_accepted_gate_events():
    """Return one SQL-ranked event per person, using gate-history status rules."""
    retired_associates = (
        select(
            AssociateQrCredentialEvent.previous_associate_id.label("retired_id"),
            AssociateQrCredentialEvent.associate_id.label("associate_pk"),
        )
        .where(AssociateQrCredentialEvent.previous_associate_id.is_not(None))
        .subquery()
    )
    current_associate_pk = func.coalesce(Associate.id, retired_associates.c.associate_pk)
    unmatched_person_id = case(
        (current_associate_pk.is_(None), GateTransaction.person_id),
        else_=None,
    )
    return (
        select(
            GateTransaction.id.label("transaction_id"),
            GateTransaction.person_type.label("person_type"),
            GateTransaction.person_id.label("person_id"),
            GateTransaction.event_type.label("event_type"),
            func.row_number()
            .over(
                partition_by=(GateTransaction.person_type, current_associate_pk, unmatched_person_id),
                order_by=(GateTransaction.scan_timestamp.desc(), GateTransaction.id.desc()),
            )
            .label("position"),
        )
        .select_from(GateTransaction)
        .outerjoin(
            Associate,
            and_(
                GateTransaction.person_type == "ASSOCIATE",
                GateTransaction.person_id == Associate.associate_id,
            ),
        )
        .outerjoin(
            retired_associates,
            and_(
                GateTransaction.person_type == "ASSOCIATE",
                GateTransaction.person_id == retired_associates.c.retired_id,
            ),
        )
        .where(
            GateTransaction.person_type.in_(("ASSOCIATE", "VISITOR")),
            GateTransaction.validation_result == "ACCEPTED",
            GateTransaction.event_type.in_(("ENTRY", "EXIT")),
        )
        .subquery()
    )


def valid_photo(upload, required=False):
    if not upload:
        if required:
            raise ValueError("Photo is required")
        return None
    if upload.size > MAX_BYTES:
        raise ValueError("Photo must be 200 KB or smaller")
    return validate_photo(upload.read(MAX_BYTES + 1), required=required)


def home(request):
    if request.session.get("operator"):
        current_date = today_local()
        context = {
            "operator": request.session["operator"],
            "csrf_token": get_token(request),
            "today": current_date.isoformat(),
            "today_label": current_date.strftime("%A, %d %B %Y"),
            "manual_exit_associate_from": hour_label(app_settings.manual_exit_associate_hour),
            "manual_exit_visitor_from": hour_label(app_settings.manual_exit_visitor_hour),
            "system_exit_at": hour_label(app_settings.system_exit_hour),
        }
        return render(request, "webapp/index.html", context)
    return render(request, "webapp/login.html", {"csrf_token": get_token(request)})


@require_GET
def health(request):
    db = None
    try:
        db = database()
        db.execute(select(1))
        return JsonResponse({"status": "ok"})
    except Exception as exc:
        logger.error("Health check failed (%s)", type(exc).__name__)
        return JsonResponse({"status": "unavailable"}, status=503)
    finally:
        if db is not None:
            db.close()


@require_POST
def login_view(request):
    body = parse_body(request)
    if not isinstance(body, dict):
        return api_error("Invalid login request", 422)
    username = str(body.get("username", "")).strip()
    password = str(body.get("password", ""))
    remote_addr = request.META.get("REMOTE_ADDR", "")
    retry_after = retry_after_seconds(username, remote_addr)
    if retry_after:
        logger.warning("Authentication throttled")
        response = api_error("Too many failed login attempts. Try again later.", 429)
        response["Retry-After"] = str(retry_after)
        return response
    if not username or len(username) > 80 or not password or len(password) > 200:
        return login_failure_response(username, remote_addr)
    db = database()
    try:
        admin = db.scalar(select(Admin).where(Admin.username == username))
        if not admin:
            try:
                hasher.verify(DUMMY_PASSWORD_HASH, password)
            except VerificationError:
                pass
            return login_failure_response(username, remote_addr)
        try:
            hasher.verify(admin.password_hash, password)
        except (VerifyMismatchError, InvalidHashError):
            return login_failure_response(username, remote_addr)
        except VerificationError:
            return login_failure_response(
                username, remote_addr, event="Login failed because a stored password hash is invalid"
            )
        if hasher.check_needs_rehash(admin.password_hash):
            admin.password_hash = hasher.hash(password)
            db.commit()
        clear_user_failures(username)
        request.session.flush()
        request.session["operator"] = {
            "id": admin.id,
            "username": admin.username,
            "role": getattr(admin, "role", "ADMIN"),
        }
        logger.info("Authentication succeeded role=%s", request.session["operator"]["role"])
        token = get_token(request)
        return JsonResponse({**request.session["operator"], "csrf_token": token})
    finally:
        db.close()


@require_GET
@signed_in
def me(request):
    return JsonResponse({**request.operator, "csrf_token": get_token(request)})


@require_POST
@signed_in
def logout_view(request):
    request.session.flush()
    return JsonResponse({"status": "ok"})


@require_GET
@roles("ADMIN", "GATE", "CANTEEN")
def summary(request):
    db = database()
    try:
        total = db.scalar(select(func.count()).select_from(Associate)) or 0
        active = db.scalar(select(func.count()).select_from(Associate).where(Associate.status == "Active")) or 0
        now = now_local()
        today = now.date()
        local_start = datetime.combine(today, time.min, tzinfo=now.tzinfo or site_tz())
        next_day = today + timedelta(days=1)
        local_end = datetime.combine(next_day, time.min, tzinfo=now.tzinfo or site_tz())

        latest_events = _latest_accepted_gate_events()
        presence_counts = db.execute(
            select(
                latest_events.c.person_type,
                func.count(func.distinct(latest_events.c.person_id)).label("people_count"),
            )
            .where(latest_events.c.position == 1, latest_events.c.event_type == "ENTRY")
            .group_by(latest_events.c.person_type)
        ).all()
        current_presence = {row.person_type: row.people_count for row in presence_counts}

        successful_meals = (
            db.scalar(
                select(func.count(CanteenTransaction.id)).where(
                    CanteenTransaction.business_date == today,
                    CanteenTransaction.scan_result == "ACCEPTED",
                )
            )
            or 0
        )
        visitor_activity_ids = union(
            select(Visitor.visitor_id.label("person_id")).where(
                Visitor.registration_timestamp >= local_start,
                Visitor.registration_timestamp < local_end,
            ),
            select(GateTransaction.person_id.label("person_id")).where(
                GateTransaction.event_date == today,
                GateTransaction.person_type == "VISITOR",
                GateTransaction.event_type == "ENTRY",
                GateTransaction.validation_result == "ACCEPTED",
            ),
        ).subquery()
        visitors_today = db.scalar(select(func.count()).select_from(visitor_activity_ids)) or 0
        refresh_after_ms = max(1000, int((local_end.timestamp() - now.timestamp()) * 1000) + 250)
        return JsonResponse(
            {
                "total": total,
                "active": active,
                "inactive": total - active,
                "date": today.isoformat(),
                "date_label": today.strftime("%A, %d %B %Y"),
                "refresh_after_ms": refresh_after_ms,
                "associates_on_site": current_presence.get("ASSOCIATE", 0),
                "visitors_on_site": current_presence.get("VISITOR", 0),
                "canteen_transactions": successful_meals,
                "visitors_today": visitors_today,
            }
        )
    finally:
        db.close()


@require_http_methods(["GET", "POST"])
@roles("ADMIN")
def associates(request):
    db = database()
    try:
        if request.method == "POST":
            form = AssociateRegistrationForm(data=request.POST, files=request.FILES)
            if not form.is_valid():
                return api_error("Invalid registration details", 422)
            values = form.domain_value
            try:
                photo = valid_photo(form.cleaned_data.get("photo"), required=True)
            except ValueError as error:
                return api_error(str(error), 422)
            if not app_settings.aadhaar_encryption_key:
                return api_error("Aadhaar encryption is not configured", 503)
            if not app_settings.effective_associate_secret:
                return api_error("Associate ID generation is not configured", 503)
            if not app_settings.effective_qr_encryption_key:
                return api_error("Associate QR credential encryption is not configured", 503)
            saved = None
            try:
                db.rollback()
                db.execute(__import__("sqlalchemy").text("BEGIN IMMEDIATE"))

                normalized_aadhaar = values.aadhaar_no.strip().replace(" ", "")
                if has_duplicate_aadhaar(db, Associate, normalized_aadhaar):
                    return api_error("Aadhaar number already registered.", 409)

                # Duplicate contact check
                existing_contact = db.scalar(select(Associate).where(Associate.contact_no == values.contact_no))
                if existing_contact:
                    return api_error("Contact number already registered.", 409)

                db.execute(Sequence.__table__.insert().prefix_with("OR IGNORE").values(name="associate_no", value=0))
                number = db.execute(
                    update(Sequence)
                    .where(Sequence.name == "associate_no")
                    .values(value=Sequence.value + 1)
                    .returning(Sequence.value)
                ).scalar_one()
                associate_no = f"WF-A-{number}"
                associate_id = _new_available_associate_id(db, associate_no, normalized_aadhaar)
                _qr_token, qr_token_hash, qr_token_encrypted = issue_associate_qr_token()
                app_settings.upload_dir.mkdir(parents=True, exist_ok=True)
                saved = app_settings.upload_dir / f"{associate_id}.jpg"
                saved.write_bytes(photo)
                associate = Associate(
                    associate_no=associate_no,
                    associate_id=associate_id,
                    name=values.name,
                    contractor_name=values.contractor_name,
                    joining_date=values.joining_date,
                    contact_no=values.contact_no,
                    emergency_contact=values.emergency_contact,
                    aadhaar_encrypted=encrypt_aadhaar(normalized_aadhaar),
                    aadhaar_last4=normalized_aadhaar[-4:],
                    photo_path=saved.name,
                    status="Active",
                    qr_token_hash=qr_token_hash,
                    qr_token_encrypted=qr_token_encrypted,
                    qr_credential_version=1,
                    qr_credential_status="ACTIVE",
                )
                db.add(associate)
                db.flush()
                db.add(
                    AssociateQrCredentialEvent(
                        associate_id=associate.id,
                        operator_id=request.operator["id"],
                        action="GENERATED",
                        credential_version=1,
                    )
                )
                db.commit()
                return JsonResponse(serialize_associate(associate), status=201)
            except AadhaarVerificationError:
                db.rollback()
                if saved:
                    saved.unlink(missing_ok=True)
                return api_error("Aadhaar uniqueness could not be verified. Contact an administrator.", 503)
            except Exception as exc:
                db.rollback()
                if saved:
                    saved.unlink(missing_ok=True)
                logger.error("Associate registration failed (%s)", type(exc).__name__)
                # Re-raise known validation errors
                if (
                    hasattr(exc, "args")
                    and exc.args
                    and isinstance(exc.args[0], str)
                    and ("already registered" in exc.args[0].lower())
                ):
                    return api_error(exc.args[0], 409)
                return api_error("Registration could not be completed", 409)
        page = max(1, int(request.GET.get("page", 1)))
        page_size = min(100, max(1, int(request.GET.get("page_size", 25))))
        sort = request.GET.get("sort", "joining_date")
        direction = request.GET.get("direction", "desc")
        fields = {
            "associate_no": Associate.associate_no,
            "worker_no": Associate.associate_no,
            "name": Associate.name,
            "joining_date": Associate.joining_date,
            "status": Associate.status,
        }
        field = fields.get(sort, Associate.associate_no)
        stmt = select(Associate)
        contact_no = re.sub(r"[\s()+-]", "", request.GET.get("contact_no", ""))[:15]
        if contact_no:
            stmt = stmt.where(Associate.contact_no.ilike(f"%{contact_no}%"))
        name = request.GET.get("name", "")[:100]
        if name:
            stmt = stmt.where(Associate.name.ilike(f"%{name}%"))
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        order = field.desc().nulls_last() if direction.lower() == "desc" else field.asc().nulls_last()
        rows = db.scalars(
            stmt.order_by(order, Associate.id.desc()).offset((page - 1) * page_size).limit(page_size)
        ).all()
        counts = {
            status: db.scalar(select(func.count()).select_from(Associate).where(Associate.status == status)) or 0
            for status in ("Active", "Inactive")
        }
        return JsonResponse(
            {
                "items": [serialize_associate(a) for a in rows],
                "page": page,
                "page_size": page_size,
                "total": total,
                "active": counts["Active"],
                "inactive": counts["Inactive"],
            }
        )
    except ValueError:
        return api_error("Invalid pagination", 422)
    finally:
        db.close()


# Backward-compatible alias
workers = associates


@require_GET
@roles("ADMIN", "GATE", "CANTEEN")
def associate_search(request):
    query = request.GET.get("q", "").strip()[:80]
    db = database()
    try:
        if query:
            matched_ids = _associate_identity_ids_for_public_id(db, query.upper()) or set()
            search_filter = or_(
                Associate.name.ilike(f"%{query}%"),
                Associate.associate_id.ilike(f"%{query}%"),
                Associate.associate_no.ilike(f"%{query}%"),
            )
            rows = db.scalars(
                select(Associate)
                .where(or_(search_filter, Associate.associate_id.in_(matched_ids)))
                .order_by(Associate.joining_date.desc().nulls_last(), Associate.id.desc())
                .limit(20)
            ).all()
        else:
            rows = []
        return JsonResponse(
            [
                {
                    "associate_id": a.associate_id,
                    "name": a.name,
                    "associate_no": a.associate_no,
                    "worker_id": a.associate_id,
                    "worker_no": a.associate_no,
                }
                for a in rows
            ],
            safe=False,
        )
    finally:
        db.close()


# Backward-compatible alias
worker_search = associate_search


def find_associate(db, associate_id):
    return db.scalar(select(Associate).where(Associate.associate_id == associate_id))


@require_GET
@roles("ADMIN", "GATE", "CANTEEN")
def associate_detail(request, associate_id):
    db = database()
    try:
        associate = find_associate(db, associate_id)
        if not associate:
            return api_error("Associate not found", 404)
        return JsonResponse(serialize_associate(associate, include_sensitive=request.operator.get("role") == "ADMIN"))
    finally:
        db.close()


# Backward-compatible alias
worker_detail = associate_detail


@require_http_methods(["POST", "PATCH"])
@roles("ADMIN")
def associate_status(request, associate_id):
    body = parse_body(request) or {}
    form = AssociateStatusForm(data=body)
    if not form.is_valid():
        return api_error("Status must be Active or Inactive", 422)
    status = form.cleaned_data["status"]
    db = database()
    try:
        associate = find_associate(db, associate_id)
        if not associate:
            return api_error("Associate not found", 404)
        associate.status = status
        db.commit()
        return JsonResponse(serialize_associate(associate))
    finally:
        db.close()


# Backward-compatible alias
worker_status = associate_status


@require_GET
@roles("ADMIN", "GATE", "CANTEEN")
def associate_photo(request, associate_id):
    db = database()
    try:
        associate = find_associate(db, associate_id)
        if not associate:
            return api_error("Photo not found", 404)
        photo_name = Path(associate.photo_path).name
        path = app_settings.upload_dir / photo_name
        if not path.is_file():
            # Backward compat: try old 'workers' directory
            old_path = app_settings.upload_dir.parent / "workers" / photo_name
            if old_path.is_file():
                path = old_path
        if not path.is_file():
            return api_error("Photo not found", 404)
        return FileResponse(path.open("rb"), content_type="image/jpeg", headers={"Cache-Control": "private, no-store"})
    finally:
        db.close()


# Backward-compatible alias
worker_photo = associate_photo


@require_GET
@roles("ADMIN")
def associate_card(request, associate_id):
    db = database()
    try:
        associate = find_associate(db, associate_id)
        if not associate:
            return api_error("Associate not found", 404)
        if associate.qr_credential_status == "ACTIVE":
            qr_value = decrypt_associate_qr_token(associate.qr_token_encrypted)
            if not qr_value:
                return api_error(
                    "QR credential cannot be decrypted. Replace the Associate ID and QR before printing a card.", 503
                )
        elif associate.qr_credential_status == "LEGACY":
            qr_value = associate.associate_id
        else:
            return api_error("QR credential is revoked. Replace the Associate ID and QR before printing a card.", 409)
        try:
            pdf = card_pdf(associate, qr_value=qr_value)
        except CardAssetError:
            return api_error("ID card cannot be generated because a required image asset is missing or invalid", 503)
        response = HttpResponse(pdf, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{associate.associate_no}.pdf"'
        response["Cache-Control"] = "private, no-store"
        return response
    finally:
        db.close()


@require_POST
@roles("ADMIN")
def associate_qr_credential(request, associate_id):
    """Replace credentials, or serve legacy QR-management integrations."""
    body = parse_body(request)
    if body is None:
        return api_error("Invalid QR credential request", 422)
    action = str(body.get("action", "")).strip().lower()
    if action not in {"replace", "regenerate", "revoke"}:
        return api_error("Action must be replace, regenerate, or revoke", 422)
    replacement_reason = str(body.get("reason", "Other")).strip()
    allowed_reasons = {"Lost ID Card", "Damaged ID Card", "QR Compromised", "Other"}
    if action == "replace" and replacement_reason not in allowed_reasons:
        return api_error("Select a valid replacement reason", 422)
    db = database()
    try:
        db.execute(__import__("sqlalchemy").text("BEGIN IMMEDIATE"))
        associate = find_associate(db, associate_id)
        if not associate:
            db.rollback()
            return api_error("Associate not found", 404)
        if action == "replace":
            if associate.status != "Active":
                db.rollback()
                return api_error("Inactive associates cannot receive replacement credentials", 409)

            previous_id = associate.associate_id
            previous_qr_hash = associate.qr_token_hash
            version = (associate.qr_credential_version or 0) + 1
            aadhaar = decrypt_aadhaar(associate.aadhaar_encrypted)
            replacement_id = _new_available_associate_id(db, associate.associate_no, aadhaar, generation=version)

            _token, token_hash, encrypted = issue_associate_qr_token(version)
            associate.associate_id = replacement_id
            associate.qr_token_hash = token_hash
            associate.qr_token_encrypted = encrypted
            associate.qr_credential_version = version
            associate.qr_credential_status = "ACTIVE"
            event_action = "REPLACED"
        elif action == "regenerate":
            associate.qr_credential_version = (associate.qr_credential_version or 0) + 1
            _token, token_hash, encrypted = issue_associate_qr_token(associate.qr_credential_version)
            associate.qr_token_hash = token_hash
            associate.qr_token_encrypted = encrypted
            associate.qr_credential_status = "ACTIVE"
            event_action = "REGENERATED"
        else:
            associate.qr_token_hash = None
            associate.qr_token_encrypted = None
            associate.qr_credential_version = (associate.qr_credential_version or 0) + 1
            associate.qr_credential_status = "REVOKED"
            event_action = "REVOKED"
        audit_event = AssociateQrCredentialEvent(
            associate_id=associate.id,
            operator_id=request.operator["id"],
            action=event_action,
            credential_version=associate.qr_credential_version,
        )
        if action == "replace":
            audit_event.previous_associate_id = previous_id
            audit_event.new_associate_id = associate.associate_id
            audit_event.previous_qr_token_hash = previous_qr_hash
            audit_event.replacement_reason = replacement_reason
            audit_event.replacement_status = "SUCCESS"
        db.add(audit_event)
        db.commit()
        if action == "replace":
            return JsonResponse(
                {
                    **serialize_associate(associate),
                    "previous_associate_id": previous_id,
                    "credential_status": associate.qr_credential_status,
                    "credential_version": associate.qr_credential_version,
                    "message": "Associate ID and QR replaced. Download the new ID card.",
                }
            )
        return JsonResponse(
            {
                "associate_id": associate.associate_id,
                "credential_status": associate.qr_credential_status,
                "credential_version": associate.qr_credential_version,
                "message": "Credential regenerated. Download a new ID card."
                if action == "regenerate"
                else "Credential revoked.",
            }
        )
    except Exception as exc:
        db.rollback()
        logger.error("Associate QR credential update failed (%s)", type(exc).__name__)
        return api_error("QR credential update could not be completed", 409)
    finally:
        db.close()


# Backward-compatible alias
worker_card = associate_card


@require_POST
@roles("ADMIN", "GATE")
def gate_scan(request):
    body = parse_body(request) or {}
    qr_code = str(body.get("qr_code", "")).strip()
    if not qr_code or len(qr_code) > 120:
        return api_error("Invalid QR code", 422)
    db = database()
    try:
        db.execute(__import__("sqlalchemy").text("BEGIN IMMEDIATE"))
        result = gate_service.process_scan(db, qr_code, request.operator["id"])
        db.commit()
        return JsonResponse(
            {
                "accepted": result.accepted,
                "event_type": result.event_type,
                "reason": result.reason,
                "person": result.person,
                "entry_time": result.entry_time,
                "remaining_seconds": result.remaining_seconds,
                "transaction_id": result.transaction_id,
            }
        )
    except Exception as exc:
        db.rollback()
        logger.error("Gate scan failed (%s)", type(exc).__name__)
        return api_error("Gate scan could not be completed", 409)
    finally:
        db.close()


@require_POST
@roles("ADMIN", "GATE")
def manual_exit(request):
    """Process a manual exit request."""
    body = parse_body(request)
    if not isinstance(body, dict):
        return api_error("Invalid manual exit request", 422)
    identity = body.get("identity", body.get("qr_code"))
    if not isinstance(identity, str):
        return api_error("Enter an Associate ID, Associate No., Visitor ID, or QR credential", 422)
    identity = identity.strip()
    if not identity or len(identity) > 120:
        return api_error("Enter a valid Associate ID, Associate No., Visitor ID, or QR credential", 422)
    db = database()
    try:
        db.execute(__import__("sqlalchemy").text("BEGIN IMMEDIATE"))
        result = gate_service.process_manual_exit(db, identity, request.operator["id"])
        db.commit()
        if result.accepted:
            message = f"Manual exit processed for {result.person['name']} ({result.person['person_type'].lower()})."
        elif result.reason == "MANUAL_EXIT_NOT_AVAILABLE" and result.person:
            cutoff = result.available_from or hour_label(
                gate_service.manual_exit_cutoff_hour(result.person["person_type"])
            )
            message = (
                f"Manual exit is available from {cutoff} site time until "
                f"{hour_label(app_settings.system_exit_hour)} System Exit."
            )
        else:
            message = {
                "INVALID_ID": "No current associate or visitor matches that identifier.",
                "AMBIGUOUS_ID": "That identifier matches more than one record. Use a unique current ID or QR credential.",
                "RETIRED_ASSOCIATE_ID": "That Associate ID has been retired. Use the current Associate ID or Associate No.",
                "ASSOCIATE_INACTIVE": "This associate is inactive and cannot be processed for manual exit.",
                "VISITOR_INACTIVE": "This visitor is inactive and cannot be processed for manual exit.",
                "VISITOR_EXPIRED": "This visitor pass has expired and cannot be exited manually; System Exit will close the open entry.",
                "NO_ENTRY_TODAY": "No open gate entry was found for this person in the current business day.",
                "ALREADY_EXITED": "An accepted exit is already recorded for this person in the current business day.",
            }.get(result.reason, "Manual exit was not permitted.")
        return JsonResponse(
            {
                "accepted": result.accepted,
                "event_type": result.event_type,
                "reason": result.reason,
                "message": message,
                "available_from": result.available_from,
                "person": result.person,
                "entry_time": result.entry_time,
                "remaining_seconds": result.remaining_seconds,
                "transaction_id": result.transaction_id,
            }
        )
    except Exception as exc:
        db.rollback()
        logger.error("Manual gate exit failed (%s)", type(exc).__name__)
        return api_error("Manual exit could not be completed", 409)
    finally:
        db.close()


@require_GET
@roles("ADMIN", "GATE")
def gate_inside(request):
    """List the latest accepted state for each person and manual-exit eligibility."""
    db = database()
    try:
        now = now_local()
        current_business_date = business_today()
        latest = _latest_accepted_gate_events()
        rows = db.scalars(
            select(GateTransaction)
            .join(latest, GateTransaction.id == latest.c.transaction_id)
            .where(latest.c.position == 1, latest.c.event_type == "ENTRY")
            .order_by(GateTransaction.scan_timestamp.asc(), GateTransaction.id.asc())
        ).all()
        details = _resolve_person_details(db, rows)
        current_ids = _current_associate_ids_for(db, {row.person_id for row in rows if row.person_type == "ASSOCIATE"})
        associate_ids = {
            current_ids.get(row.person_id, row.person_id) for row in rows if row.person_type == "ASSOCIATE"
        }
        visitor_ids = {row.person_id for row in rows if row.person_type == "VISITOR"}
        associates = (
            db.scalars(select(Associate).where(Associate.associate_id.in_(associate_ids))).all()
            if associate_ids
            else []
        )
        visitors = db.scalars(select(Visitor).where(Visitor.visitor_id.in_(visitor_ids))).all() if visitor_ids else []
        associates_by_id = {person.associate_id: person for person in associates}
        visitors_by_id = {person.visitor_id: person for person in visitors}
        items = []
        for row in rows:
            if row.person_type == "ASSOCIATE":
                person_id = current_ids.get(row.person_id, row.person_id)
                record = associates_by_id.get(person_id)
                number = record.associate_no if record else None
            else:
                person_id = row.person_id
                record = visitors_by_id.get(person_id)
                number = record.visitor_no if record else None
            status = record.status if record else None
            if isinstance(record, Visitor) and status == "Active":
                expiration = record.expiration_timestamp
                if expiration.tzinfo is None:
                    expiration = expiration.replace(tzinfo=site_tz())
                if now > expiration:
                    status = "Expired"
            allowed, available_from = gate_service.manual_exit_policy(row.person_type, now)
            pending_system_exit = row.event_date < current_business_date
            name, photo_url = details.get(row.person_id, (None, None))
            items.append(
                {
                    "person_type": row.person_type,
                    "person_id": person_id,
                    "number": number,
                    "name": name,
                    "photo_url": photo_url,
                    "status": status,
                    "entry_transaction_id": row.id,
                    "entry_time": row.scan_timestamp.isoformat() if row.scan_timestamp else None,
                    "event_date": row.event_date.isoformat(),
                    "pending_system_exit": pending_system_exit,
                    "manual_exit_available": bool(allowed and status == "Active" and not pending_system_exit),
                    "manual_exit_available_from": available_from,
                }
            )
        return JsonResponse(
            {
                "items": items,
                "total": len(items),
                "business_date": current_business_date.isoformat(),
                "policy": {
                    "associate_from": hour_label(app_settings.manual_exit_associate_hour),
                    "visitor_from": hour_label(app_settings.manual_exit_visitor_hour),
                    "system_exit_at": hour_label(app_settings.system_exit_hour),
                },
            }
        )
    finally:
        db.close()


@require_GET
@roles("ADMIN", "GATE")
def gate_history(request):
    db = database()
    try:
        page = max(1, int(request.GET.get("page", 1)))
        size = min(100, max(1, int(request.GET.get("page_size", 25))))
        date_bounds = _transaction_date_bounds(request.GET, legacy_date_param="event_date", today=today_local())
        stmt = _filter_gate_transaction_dates(
            select(GateTransaction), request.GET, date_bounds, legacy_date_param="event_date"
        )
        if request.GET.get("person_type"):
            pt = request.GET["person_type"].upper()
            # Accept both legacy WORKER and new ASSOCIATE
            if pt == "WORKER":
                pt = "ASSOCIATE"
            stmt = stmt.where(GateTransaction.person_type == pt)
        if request.GET.get("event_type"):
            stmt = stmt.where(GateTransaction.event_type == request.GET["event_type"].upper())
        if request.GET.get("person_id"):
            public_id = request.GET["person_id"].strip().upper()
            identity_ids = _associate_identity_ids_for_public_id(db, public_id)
            stmt = stmt.where(GateTransaction.person_id.in_(identity_ids or {public_id}))
        if request.GET.get("result"):
            stmt = stmt.where(GateTransaction.validation_result == request.GET["result"].upper())
        presence = request.GET.get("presence", "").upper()
        if presence:
            presence_types = {
                "ASSOCIATES_INSIDE": "ASSOCIATE",
                "WORKERS_INSIDE": "ASSOCIATE",
                "VISITORS_INSIDE": "VISITOR",
            }
            if presence not in presence_types:
                return api_error("Invalid presence filter", 422)
            latest_presence = _latest_accepted_gate_events()
            inside_entries = select(latest_presence.c.transaction_id).where(
                latest_presence.c.position == 1,
                latest_presence.c.event_type == "ENTRY",
                latest_presence.c.person_type == presence_types[presence],
            )
            stmt = stmt.where(GateTransaction.id.in_(inside_entries))
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.scalars(
            stmt.order_by(GateTransaction.scan_timestamp.desc().nulls_last(), GateTransaction.id.desc())
            .offset((page - 1) * size)
            .limit(size)
        ).all()
        pmap = _resolve_person_details(db, rows, "person_id")
        items = [serialize_gate(r, *pmap.get(r.person_id, (None, None))) for r in rows]
        return JsonResponse({"items": items, "page": page, "page_size": size, "total": total})
    except TransactionDateFilterError as exc:
        return api_error(str(exc), 422)
    except ValueError:
        return api_error("Invalid filter", 422)
    finally:
        db.close()


@require_GET
@roles("ADMIN", "GATE")
def gate_report(request):
    db = database()
    try:
        date_bounds = _transaction_date_bounds(
            request.GET, legacy_date_param="report_date", default_today=True, today=today_local()
        )
        target_start, target_end = date_bounds
        retired_associates = (
            select(
                AssociateQrCredentialEvent.previous_associate_id.label("retired_id"),
                AssociateQrCredentialEvent.associate_id.label("associate_pk"),
            )
            .where(AssociateQrCredentialEvent.previous_associate_id.is_not(None))
            .subquery()
        )
        canonical_associate_pk = func.coalesce(Associate.id, retired_associates.c.associate_pk)
        accepted = GateTransaction.validation_result == "ACCEPTED"
        counts_stmt = (
            select(
                func.count(GateTransaction.id).label("total_transactions"),
                func.coalesce(
                    func.sum(
                        case(
                            (
                                and_(
                                    GateTransaction.validation_result == "ACCEPTED",
                                    GateTransaction.event_type == "ENTRY",
                                ),
                                1,
                            ),
                            else_=0,
                        )
                    ),
                    0,
                ).label("accepted_entries"),
                func.coalesce(
                    func.sum(
                        case(
                            (
                                and_(
                                    GateTransaction.validation_result == "ACCEPTED",
                                    GateTransaction.event_type == "EXIT",
                                ),
                                1,
                            ),
                            else_=0,
                        )
                    ),
                    0,
                ).label("accepted_exits"),
                func.coalesce(
                    func.sum(case((GateTransaction.validation_result == "REJECTED", 1), else_=0)),
                    0,
                ).label("rejected"),
                (
                    func.count(
                        func.distinct(
                            case(
                                (and_(accepted, GateTransaction.person_type == "ASSOCIATE"), canonical_associate_pk),
                                else_=None,
                            )
                        )
                    )
                    + func.count(
                        func.distinct(
                            case(
                                (and_(accepted, GateTransaction.person_type == "VISITOR"), GateTransaction.person_id),
                                else_=None,
                            )
                        )
                    )
                    + func.count(
                        func.distinct(
                            case(
                                (
                                    and_(accepted, GateTransaction.person_type.not_in(("ASSOCIATE", "VISITOR"))),
                                    GateTransaction.person_id,
                                ),
                                else_=None,
                            )
                        )
                    )
                ).label("unique_persons"),
            )
            .select_from(GateTransaction)
            .outerjoin(
                Associate,
                and_(GateTransaction.person_type == "ASSOCIATE", GateTransaction.person_id == Associate.associate_id),
            )
            .outerjoin(
                retired_associates,
                and_(
                    GateTransaction.person_type == "ASSOCIATE",
                    GateTransaction.person_id == retired_associates.c.retired_id,
                ),
            )
        )
        counts = db.execute(
            _filter_gate_transaction_dates(
                counts_stmt, request.GET, date_bounds, legacy_date_param="report_date", default_today=True
            )
        ).one()
        rows_stmt = _filter_gate_transaction_dates(
            select(GateTransaction), request.GET, date_bounds,
            legacy_date_param="report_date", default_today=True,
        )
        rows = list(
            db.scalars(
                rows_stmt.order_by(GateTransaction.scan_timestamp.desc().nulls_last(), GateTransaction.id.desc())
            )
        )
        latest_people_events = _latest_accepted_gate_events()
        inside_rows = db.scalars(
            select(GateTransaction)
            .join(latest_people_events, GateTransaction.id == latest_people_events.c.transaction_id)
            .where(latest_people_events.c.position == 1, latest_people_events.c.event_type == "ENTRY")
            .order_by(GateTransaction.scan_timestamp.desc(), GateTransaction.id.desc())
        ).all()
        details = _resolve_person_details(db, [*inside_rows, *rows])
        inside_people = [serialize_gate(event, *details.get(event.person_id, (None, None))) for event in inside_rows]
        return JsonResponse(
            {
                "date": target_start.isoformat(),
                "date_start": target_start.isoformat(),
                "date_end": target_end.isoformat(),
                "total_transactions": counts.total_transactions,
                "accepted_entries": counts.accepted_entries,
                "accepted_exits": counts.accepted_exits,
                "estimated_associates_inside": sum(event.person_type == "ASSOCIATE" for event in inside_rows),
                "estimated_visitors_inside": sum(event.person_type == "VISITOR" for event in inside_rows),
                # Backward-compatible aliases
                "estimated_workers_inside": sum(event.person_type == "ASSOCIATE" for event in inside_rows),
                "associates_inside": [person for person in inside_people if person["person_type"] == "ASSOCIATE"],
                "visitors_inside": [person for person in inside_people if person["person_type"] == "VISITOR"],
                # Backward-compatible aliases
                "workers_inside": [person for person in inside_people if person["person_type"] == "ASSOCIATE"],
                "rejected": counts.rejected,
                "unique_persons": counts.unique_persons,
                "transactions": [serialize_gate(row, *details.get(row.person_id, (None, None))) for row in rows],
            }
        )
    except TransactionDateFilterError as exc:
        return api_error(str(exc), 422)
    except ValueError:
        return api_error("Invalid report date", 422)
    finally:
        db.close()


@require_http_methods(["GET", "POST"])
@roles("ADMIN", "GATE")
def visitors(request):
    db = database()
    try:
        if request.method == "POST":
            form = VisitorRegistrationForm(data=request.POST, files=request.FILES)
            if not form.is_valid():
                return api_error("Invalid visitor details", 422)
            values = form.domain_value
            try:
                photo = valid_photo(form.cleaned_data.get("photo"))
            except ValueError as error:
                return api_error(str(error), 422)
            if not app_settings.aadhaar_encryption_key:
                return api_error("Aadhaar encryption is not configured", 503)
            saved = None
            try:
                db.execute(__import__("sqlalchemy").text("BEGIN IMMEDIATE"))
                visitor = register_visitor(
                    db,
                    name=values.name,
                    company_name=values.company_name,
                    location=values.location,
                    host=values.host,
                    purpose=values.purpose,
                    contact_no=values.contact_no,
                    aadhaar_no=values.aadhaar_no,
                    photo_path=None,
                    operator_id=request.operator["id"],
                )
                if photo:
                    app_settings.visitor_upload_dir.mkdir(parents=True, exist_ok=True)
                    saved = app_settings.visitor_upload_dir / f"{visitor.visitor_id}.jpg"
                    saved.write_bytes(photo)
                    visitor.photo_path = saved.name
                    db.flush()
                db.commit()
                return JsonResponse(serialize_visitor(visitor), status=201)
            except AadhaarVerificationError:
                db.rollback()
                if saved:
                    saved.unlink(missing_ok=True)
                return api_error("Aadhaar uniqueness could not be verified. Contact an administrator.", 503)
            except ValueError as ve:
                db.rollback()
                if saved:
                    saved.unlink(missing_ok=True)
                return api_error(str(ve), 409)
            except Exception as exc:
                db.rollback()
                if saved:
                    saved.unlink(missing_ok=True)
                logger.error("Visitor registration failed (%s)", type(exc).__name__)
                return api_error("Registration could not be completed", 409)
        page = max(1, int(request.GET.get("page", 1)))
        size = min(100, max(1, int(request.GET.get("page_size", 25))))
        date_bounds = _transaction_date_bounds(request.GET, default_today=True)
        start_date, end_date = date_bounds
        local_start = datetime.combine(start_date, time.min, tzinfo=site_tz())
        try:
            end_exclusive_date = end_date + timedelta(days=1)
            local_end = datetime.combine(end_exclusive_date, time.min, tzinfo=site_tz())
        except OverflowError:
            # DateTime's maximum value is a safe exclusive sentinel for year 9999.
            local_end = datetime.max.replace(tzinfo=site_tz())

        # SQLite stores the site-local wall-clock timestamp without the UTC offset.
        # SQLAlchemy binds these aware local boundaries using that same convention.
        date_clause = (
            Visitor.registration_timestamp >= local_start,
            Visitor.registration_timestamp < local_end,
        )
        expire_stale_visitors(db)
        stmt = select(Visitor).where(*date_clause)
        contact_no = re.sub(r"[\s()+-]", "", request.GET.get("contact_no", ""))[:15]
        if contact_no:
            stmt = stmt.where(Visitor.contact_no.ilike(f"%{contact_no}%"))
        if request.GET.get("name"):
            stmt = stmt.where(Visitor.name.ilike(f"%{request.GET['name'][:100]}%"))
        status = request.GET.get("status", "")
        if status:
            stmt = stmt.where(Visitor.status == status)
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.scalars(
            stmt.order_by(Visitor.registration_timestamp.desc().nulls_last(), Visitor.id.desc())
            .offset((page - 1) * size)
            .limit(size)
        ).all()
        period_counts = db.execute(
            select(
                func.count(Visitor.id).label("total_visitors"),
                func.sum(case((Visitor.status == "Active", 1), else_=0)).label("active"),
                func.sum(case((Visitor.status == "Inactive", 1), else_=0)).label("inactive"),
            ).where(*date_clause)
        ).one()
        return JsonResponse(
            {
                "items": [serialize_visitor(v) for v in rows],
                "page": page,
                "page_size": size,
                "total": total,
                "total_visitors": period_counts.total_visitors or 0,
                "active": period_counts.active or 0,
                "inactive": period_counts.inactive or 0,
            }
        )
    except TransactionDateFilterError as exc:
        return api_error(str(exc), 422)
    except ValueError:
        return api_error("Invalid pagination", 422)
    finally:
        db.close()


@require_GET
@roles("ADMIN", "GATE")
def visitor_detail(request, visitor_id):
    db = database()
    try:
        visitor = db.scalar(select(Visitor).where(Visitor.visitor_id == visitor_id))
        return JsonResponse(serialize_visitor(visitor)) if visitor else api_error("Visitor not found", 404)
    finally:
        db.close()


@require_GET
@roles("ADMIN", "GATE")
def visitor_photo(request, visitor_id):
    db = database()
    try:
        visitor = db.scalar(select(Visitor).where(Visitor.visitor_id == visitor_id))
        path = (
            app_settings.visitor_upload_dir / Path(visitor.photo_path).name if visitor and visitor.photo_path else None
        )
        if not path or not path.is_file():
            return api_error("Photo not found", 404)
        return FileResponse(path.open("rb"), content_type="image/jpeg", headers={"Cache-Control": "private, no-store"})
    finally:
        db.close()


@require_GET
@roles("ADMIN", "GATE")
def visitor_card(request, visitor_id):
    db = database()
    try:
        visitor = db.scalar(select(Visitor).where(Visitor.visitor_id == visitor_id))
        if not visitor:
            return api_error("Visitor not found", 404)
        try:
            pdf = visitor_card_pdf(visitor)
        except CardAssetError:
            return api_error("ID card cannot be generated because a required asset is missing", 503)
        response = HttpResponse(pdf, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{visitor.visitor_no}.pdf"'
        response["Cache-Control"] = "private, no-store"
        return response
    finally:
        db.close()


@require_POST
@roles("ADMIN", "CANTEEN")
def canteen_scan(request):
    body = parse_body(request) or {}
    qr_code = str(body.get("qr_code", "")).strip()
    if not qr_code or len(qr_code) > 120:
        return api_error("Invalid QR code", 422)
    db = database()
    try:
        db.execute(__import__("sqlalchemy").text("BEGIN IMMEDIATE"))
        result = canteen_service.process_scan(db, qr_code, request.operator["id"])
        db.commit()
        return JsonResponse(
            {
                "accepted": result.accepted,
                "reason": result.reason,
                "person": result.person,
                "gate_entry_time": result.gate_entry_time,
                "transaction_id": result.transaction_id,
                "meal_type": result.meal_type,
            }
        )
    except Exception as exc:
        db.rollback()
        logger.error("Canteen scan failed (%s)", type(exc).__name__)
        return api_error("Canteen scan could not be completed", 409)
    finally:
        db.close()


@require_POST
@roles("ADMIN", "GATE", "CANTEEN")
def qr_decode(request):
    frame = request.FILES.get("frame")
    if not frame or frame.size <= 0 or frame.size > 512 * 1024:
        return api_error("Invalid QR camera frame", 422)
    if frame.content_type not in ("image/jpeg", "image/png"):
        return api_error("QR camera frame must be JPEG or PNG", 422)
    try:
        from PIL import Image, UnidentifiedImageError
        import zxingcpp

        image = Image.open(frame)
        if image.width * image.height > 1_500_000:
            return api_error("QR camera frame is too large", 422)
        image = image.convert("RGB")
        codes = zxingcpp.read_barcodes(image, formats=zxingcpp.BarcodeFormat.QRCode)
        qr_code = next((code.text.strip() for code in codes if code.text.strip()), "")
        return JsonResponse({"qr_code": qr_code})
    except (UnidentifiedImageError, OSError, ValueError):
        return api_error("Could not read the QR camera frame", 422)


@require_GET
@roles("ADMIN", "CANTEEN")
def canteen_history(request):
    db = database()
    try:
        page = max(1, int(request.GET.get("page", 1)))
        size = min(100, max(1, int(request.GET.get("page_size", 25))))
        date_bounds = _transaction_date_bounds(request.GET, legacy_date_param="business_date")
        stmt = _filter_transaction_dates(select(CanteenTransaction), CanteenTransaction.business_date, date_bounds)
        person_id = request.GET.get("person_id") or request.GET.get("worker_id")
        if person_id:
            public_id = person_id.strip().upper()
            identity_ids = _associate_identity_ids_for_public_id(db, public_id)
            stmt = stmt.where(CanteenTransaction.person_id.in_(identity_ids or {public_id}))
        if request.GET.get("result"):
            stmt = stmt.where(CanteenTransaction.scan_result == request.GET["result"].upper())
        if request.GET.get("person_type"):
            pt = request.GET["person_type"].upper()
            if pt == "WORKER":
                pt = "ASSOCIATE"
            stmt = stmt.where(CanteenTransaction.person_type == pt)
        if request.GET.get("meal_type"):
            stmt = stmt.where(CanteenTransaction.meal_type == request.GET["meal_type"])
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.scalars(
            stmt.order_by(CanteenTransaction.scan_timestamp.desc().nulls_last(), CanteenTransaction.id.desc())
            .offset((page - 1) * size)
            .limit(size)
        ).all()
        pmap = _resolve_person_details(db, rows, "person_id")
        items = [serialize_canteen(r, *pmap.get(r.person_id, (None, None))) for r in rows]
        return JsonResponse({"items": items, "page": page, "page_size": size, "total": total})
    except TransactionDateFilterError as exc:
        return api_error(str(exc), 422)
    except ValueError:
        return api_error("Invalid filter", 422)
    finally:
        db.close()


@require_GET
@roles("ADMIN", "CANTEEN")
def canteen_report(request):
    db = database()
    try:
        date_bounds = _transaction_date_bounds(request.GET, legacy_date_param="report_date", default_today=True)
        target_start, target_end = date_bounds
        rows_stmt = _filter_transaction_dates(
            select(CanteenTransaction), CanteenTransaction.business_date, date_bounds
        ).order_by(CanteenTransaction.scan_timestamp.desc().nulls_last(), CanteenTransaction.id.desc())
        rows = list(db.scalars(rows_stmt))
        accepted = [r for r in rows if r.scan_result == "ACCEPTED"]
        rejected = [r for r in rows if r.scan_result == "REJECTED"]
        person_details = _resolve_person_details(db, rows, "person_id")
        associate_id_aliases = _current_associate_ids_for(
            db, {row.person_id for row in rows if row.person_type == "ASSOCIATE"}
        )

        def person_key(row):
            return associate_id_aliases.get(row.person_id, row.person_id)

        # Per-meal statistics
        meal_stats = {}
        for meal_name in ("Breakfast", "Lunch", "Supper", "Dinner"):
            meal_accepted = [r for r in accepted if r.meal_type == meal_name]
            meal_stats[meal_name.lower()] = {
                "total": len(meal_accepted),
                "associates": len({person_key(r) for r in meal_accepted if r.person_type == "ASSOCIATE"}),
                "visitors": len({r.person_id for r in meal_accepted if r.person_type == "VISITOR"}),
            }
        unique_people = {(r.person_type, person_key(r)) for r in accepted}
        unique_associates = {person_key(r) for r in accepted if r.person_type == "ASSOCIATE"}
        unique_visitors = {r.person_id for r in accepted if r.person_type == "VISITOR"}
        return JsonResponse(
            {
                "date": target_start.isoformat(),
                "date_start": target_start.isoformat(),
                "date_end": target_end.isoformat(),
                "total_scans": len(rows),
                "successful_scans": len(accepted),
                "unique_people": len(unique_people),
                "unique_associates": len(unique_associates),
                "unique_visitors": len(unique_visitors),
                # Backward-compatible alias
                "unique_workers": len(unique_associates),
                "rejected_scans": len(rejected),
                "duplicate_attempts": sum(r.rejection_reason == "MEAL_ALREADY_CONSUMED" for r in rejected),
                "no_gate_entry": sum(r.rejection_reason == "NO_GATE_ENTRY" for r in rejected),
                "meal_stats": meal_stats,
                "transactions": [serialize_canteen(r, *person_details.get(r.person_id, (None, None))) for r in rows],
            }
        )
    except TransactionDateFilterError as exc:
        return api_error(str(exc), 422)
    except ValueError:
        return api_error("Invalid report date", 422)
    finally:
        db.close()
