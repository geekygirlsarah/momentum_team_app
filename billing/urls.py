from django.urls import path

from . import views

app_name = "billing"

urlpatterns = [
    path("", views.BillingOverviewView.as_view(), name="overview"),
    path("print/", views.BillingPrintView.as_view(), name="print"),
    path("accept/", views.AcceptView.as_view(), name="accept"),
    path("statements/<int:pk>/", views.StatementView.as_view(), name="statement"),
]
