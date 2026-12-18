from django.urls import path

from core import views_admin, views_auth, views_main, views_reports

handler403 = "core.views_errors.forbidden"
handler404 = "core.views_errors.not_found"
handler500 = "core.views_errors.server_error"

urlpatterns = [
    # authentication (public)
    path("login/", views_auth.login_view, name="login"),
    path("password/forgot/", views_auth.password_forgot, name="password_forgot"),
    path("password/reset/<str:token>/", views_auth.password_reset, name="password_reset"),
    # authenticated, all roles
    path("logout/", views_auth.logout_view, name="logout"),
    path("account/", views_auth.account, name="account"),
    path("account/password/", views_auth.password_change, name="password_change"),
    # main / time tracking
    path("", views_main.main, name="main"),
    path("start/", views_main.start, name="start"),
    path("entries/new/", views_main.entry_edit, name="entry_new"),
    path("entries/<int:pk>/edit/", views_main.entry_edit, name="entry_edit"),
    path("entries/<int:pk>/pause/", views_main.pause, name="entry_pause"),
    path("entries/<int:pk>/resume/", views_main.resume, name="entry_resume"),
    path("entries/<int:pk>/stop/", views_main.stop, name="entry_stop"),
    path("entries/<int:pk>/delete/", views_main.delete, name="entry_delete"),
    path("entries/<int:pk>/submitted/", views_main.toggle_submitted, name="entry_submitted"),
    path("api/current/", views_main.api_current, name="api_current"),
    # reports
    path("reports/", views_reports.reports, name="reports"),
    path("reports/export/", views_reports.export, name="reports_export"),
    # audit log (Auditor role only)
    path("audit/", views_reports.audit_log, name="audit"),
    # admin
    path("manage/", views_admin.index, name="manage"),
    path("manage/users/", views_admin.users, name="manage_users"),
    path("manage/users/new/", views_admin.user_edit, name="manage_user_new"),
    path("manage/users/<int:pk>/edit/", views_admin.user_edit, name="manage_user_edit"),
    path("manage/users/<int:pk>/active/", views_admin.user_toggle, name="manage_user_toggle"),
    path("manage/users/<int:pk>/force-reset/", views_admin.user_force_reset, name="manage_user_reset"),
    path("manage/<str:kind>/", views_admin.ref_list, name="manage_ref"),
    path("manage/<str:kind>/<int:pk>/edit/", views_admin.ref_edit, name="manage_ref_edit"),
    path("manage/<str:kind>/<int:pk>/active/", views_admin.ref_toggle, name="manage_ref_toggle"),
]
