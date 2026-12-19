"""URL configuration for the staged scoped-authentication cutover."""

from GoSAdminPortal import urls as legacy

handler400 = legacy.handler400
handler403 = legacy.handler403
handler404 = legacy.handler404
handler500 = legacy.handler500

urlpatterns = [
    pattern
    for pattern in legacy.urlpatterns
    if pattern is not legacy.legacy_account_urls
]
