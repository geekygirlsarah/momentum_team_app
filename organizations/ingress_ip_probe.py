"""Temporary, restricted comparison of the public ingress client-IP header."""

from django.conf import settings
from django.http import HttpResponseNotFound, JsonResponse
from django.shortcuts import render
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables

from organizations.login_client_ip import (
    ClientIPError,
    normalize_ip_address,
    resolve_login_client_ip,
)
from organizations.platform_views import SuperuserRequiredMixin

TEST_IP = "203.0.113.42"


@method_decorator(never_cache, name="dispatch")
class IngressIPProbeView(SuperuserRequiredMixin, View):
    def dispatch(self, request, *args, **kwargs):
        if (
            not getattr(settings, "INGRESS_IP_PROBE_ENABLED", False)
            or getattr(request, "organization", None) is not None
            or not getattr(request, "_is_platform_domain", False)
        ):
            return HttpResponseNotFound("Not Found")
        return super().dispatch(request, *args, **kwargs)

    def get(self, request):
        return render(
            request, "platform_admin/ingress_ip_probe.html", {"test_ip": TEST_IP}
        )

    @method_decorator(sensitive_post_parameters("expected_ip"))
    @method_decorator(sensitive_variables("expected_ip", "received_ip"))
    def post(self, request):
        try:
            expected_ip = normalize_ip_address(request.POST.get("expected_ip", ""))
        except ValueError:
            return JsonResponse(
                {"error": "Enter a valid public IP address."}, status=400
            )
        if not expected_ip.is_global:
            return JsonResponse(
                {"error": "Enter a globally routable public IP address."},
                status=400,
            )
        try:
            received_ip = normalize_ip_address(
                resolve_login_client_ip(request, allow_local=False)
            )
        except ClientIPError:
            result = "missing_or_invalid"
        else:
            if received_ip == expected_ip:
                result = "matches_expected"
            elif received_ip == normalize_ip_address(TEST_IP):
                result = "matches_test_value"
            else:
                result = "different"
        return JsonResponse({"result": result})
