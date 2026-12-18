from django.shortcuts import render

from . import audit


def forbidden(request, exception=None):
    try:
        audit.record_denied(request)
    except Exception:
        pass
    return render(request, "core/error.html", {"code": 403, "title": "Not allowed",
                                               "message": "You do not have permission to do that."}, status=403)


def not_found(request, exception=None):
    return render(request, "core/error.html", {"code": 404, "title": "Not found",
                                               "message": "That page does not exist."}, status=404)


def server_error(request):
    # Deliberately static: no details, no database access. Admins are emailed by the logging handler.
    from django.http import HttpResponseServerError
    return HttpResponseServerError(
        "<!doctype html><title>Error</title><body style='font-family:sans-serif;background:#0d1117;color:#e6edf3;"
        "padding:2rem'><h1>Something went wrong</h1><p>The problem has been reported. Please try again shortly.</p></body>",
        content_type="text/html")


def csrf_failure(request, reason=""):
    try:
        audit.record_denied(request, "security.csrf_failure")
    except Exception:
        pass
    return render(request, "core/error.html", {"code": 403, "title": "Session expired",
                                               "message": "Your form expired or could not be verified. Reload the page and try again."}, status=403)
