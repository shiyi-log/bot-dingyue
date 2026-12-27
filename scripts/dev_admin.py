"""Vben 本机调试身份，只在回环开发服务器中加载。"""

from django.conf import settings
from django.contrib.auth import SESSION_KEY, get_user_model
from django.db import DatabaseError
from django.http import HttpRequest, JsonResponse

from botcore.api.operator_access import _is_direct_loopback_request, is_named_staff_admin


_MANUAL_LOGIN = "dev_manual_login"


class LocalAdminMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request: HttpRequest):
        username = settings.BOT_DEV_SUPERUSER
        if (
            not username or not settings.BOT_LOCAL_SUPPORT_SETTINGS
            or settings.BOT_BACKOFFICE_REQUIRE_AUTH or settings.DJANGO_ENV != "development"
            or not request.path_info.startswith("/api/") or not _is_direct_loopback_request(request)
        ):
            return self.get_response(request)

        # 先检查会话键。Django 解析过期身份时可能清空会话，不能在同一请求中自动提权。
        if (
            SESSION_KEY not in request.session and not request.session.get(_MANUAL_LOGIN)
            and not request.user.is_authenticated
        ):
            try:
                user = get_user_model().objects.filter(username=username).first()
            except DatabaseError:
                return JsonResponse({"detail": "暂时无法读取调试账号。"}, status=503)
            if user is not None and is_named_staff_admin(user):
                # 只为本次请求提供身份，权限、模块、CSRF 及事务内复核仍走正式处理链。
                request.user = user

        response = self.get_response(request)
        if (
            request.method == "DELETE" and response.status_code == 200 and request.resolver_match
            and request.resolver_match.view_name in {"backoffice-session", "private-support-session"}
        ):
            # 显式退出后允许切换普通账号，不将下一次请求自动恢复为超管。
            request.session[_MANUAL_LOGIN] = True
            request.session.set_expiry(0)
        return response
