from django.urls import path
from webapp import attendance_views, views

urlpatterns = [
    path("", views.home, name="home"),
    path("api/health", views.health),
    path("api/auth/login", views.login_view),
    path("api/auth/me", views.me),
    path("api/auth/logout", views.logout_view),
    path("api/summary", views.summary),
    path("api/qr/decode", views.qr_decode),
    # Attendance Overview (Associate Management sub-page, ADMIN only)
    path("api/attendance/overview", attendance_views.attendance_overview, name="attendance-overview"),
    path("api/attendance/associates", attendance_views.attendance_associates, name="attendance-associates"),
    path("api/attendance/export", attendance_views.attendance_export, name="attendance-export"),
    # Associate endpoints (primary)
    path("api/associates", views.associates),
    path("api/associates/search", views.associate_search),
    path("api/associates/<str:associate_id>", views.associate_detail),
    path("api/associates/<str:associate_id>/status", views.associate_status),
    path("api/associates/<str:associate_id>/photo", views.associate_photo),
    path("api/associates/<str:associate_id>/id-card", views.associate_card),
    path("api/associates/<str:associate_id>/qr-credential", views.associate_qr_credential),
    # Backward-compatible worker endpoints (aliases)
    path("api/workers", views.workers),
    path("api/workers/search", views.worker_search),
    path("api/workers/<str:associate_id>", views.worker_detail),
    path("api/workers/<str:associate_id>/status", views.worker_status),
    path("api/workers/<str:associate_id>/photo", views.worker_photo),
    path("api/workers/<str:associate_id>/id-card", views.worker_card),
    path("api/workers/<str:associate_id>/qr-credential", views.associate_qr_credential),
    # Gate endpoints
    path("api/gate/scan", views.gate_scan),
    path("api/gate/manual-exit", views.manual_exit),
    path("api/gate/inside", views.gate_inside),
    path("api/gate/transactions", views.gate_history),
    path("api/gate/report", views.gate_report),
    # Visitor endpoints
    path("api/visitors", views.visitors),
    path("api/visitors/<str:visitor_id>", views.visitor_detail),
    path("api/visitors/<str:visitor_id>/photo", views.visitor_photo),
    path("api/visitors/<str:visitor_id>/id-card", views.visitor_card),
    # Canteen endpoints
    path("api/canteen/scan", views.canteen_scan),
    path("api/canteen/transactions", views.canteen_history),
    path("api/canteen/report", views.canteen_report),
]
