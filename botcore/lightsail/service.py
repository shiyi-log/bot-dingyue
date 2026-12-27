"""管理密钥、复核目标，在调用收费或不可逆操作前持久化请求编号。"""

import json
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import UUID

from django.contrib.auth import get_user_model
from django.db import DatabaseError, IntegrityError, transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from botcore.crypto import decrypt_text, encrypt_text
from botcore.db_retry import retry_sqlite_write
from botcore.lightsail.client import LightsailClient, LightsailError, LightsailOperationFailed, available_regions
from botcore.models import LightsailAccount, LightsailOperation
from botcore.modules import module_enabled
from botcore.network import lock_network, network_enabled
from botcore.network_health import pulse, request_generation
from botcore.tron.persistence import reserve_sqlite_write


_STALE = "账号已变更或停用，请刷新后重试。"
_NETWORK = "aws_lightsail"
_PENDING = {"NotStarted", "Started"}
_RESERVATION = timedelta(minutes=2)
_BUSY = "该实例已有操作正在处理或结果未知，请先查询原请求并核对实例状态。"
_ALLOWED_STATES = {
    "start": {"stopped"}, "stop": {"running"}, "reboot": {"running"}, "delete": {"running", "stopped"},
}


def _lock_account_change(account_id: int, version: int) -> None:
    """新占位也先锁定账号。结果未知时保留原版本的人工核对入口。"""
    accounts = LightsailAccount.objects.filter(pk=account_id, version=version)
    reserve_sqlite_write(accounts, "version")
    if not accounts.select_for_update().exists():
        raise LightsailError(_STALE, 409)
    regions = {_scope(account_id, version, region): region for region in available_regions()}
    unresolved = LightsailOperation.objects.filter(
        scope_digest__in=regions.keys(), active_target__isnull=False, operation_id="", status="Unknown",
    ).values_list("scope_digest", flat=True).first()
    if unresolved:
        raise LightsailError(f"请先在 {regions[unresolved]} 核对并解除结果未知的操作，再修改或移除账号。", 409)


@retry_sqlite_write
@sensitive_variables()
def save_account(data: dict, account_id: int | None = None) -> LightsailAccount:
    fields = data.copy()
    if "access_key_id" in fields:
        access = fields.pop("access_key_id")
        fields.update(
            access_key_ciphertext=encrypt_text(access),
            secret_key_ciphertext=encrypt_text(fields.pop("secret_access_key")),
            access_key_hint="••••" + access[-4:],
        )
    try:
        with transaction.atomic():
            if account_id is None:
                return LightsailAccount.objects.create(**fields)
            version = fields.pop("version")
            _lock_account_change(account_id, version)
            if not LightsailAccount.objects.filter(pk=account_id, version=version).update(
                **fields, version=version + 1, updated_at=timezone.now(),
            ):
                raise LightsailError(_STALE, 409)
            return LightsailAccount.objects.get(pk=account_id)
    except IntegrityError:
        raise LightsailError("账号名称已被使用，请换一个名称。", 409) from None


@retry_sqlite_write
@transaction.atomic
def remove_account(account_id: int, version: int) -> None:
    _lock_account_change(account_id, version)
    deleted, _ = LightsailAccount.objects.filter(pk=account_id, version=version).delete()
    if not deleted:
        raise LightsailError(_STALE, 409)


def check_module():
    if not module_enabled("lightsail"):
        raise LightsailError("AWS 光帆模块已关闭。", 403)


def network_allowed() -> bool:
    return network_enabled(_NETWORK)


def _require_cloud(expected: str | None = None, *, lock: bool = False) -> str:
    check_module()
    revision = request_generation(_NETWORK) if not lock or lock_network(_NETWORK) else None
    if revision is None:
        raise LightsailError("AWS 网络访问已关闭，请联系管理员检查 AWS 联网许可，任务信息可在运行设置中查看。", 503)
    if expected is not None and revision != expected:
        raise LightsailError("AWS 网络设置已变更，请刷新后重新确认。", 409)
    return revision


def _cloud_call(revision: str, operation, *args):
    """只记录实际云端请求结果。读取本地账号、预检拦截和重放回执都不代表 AWS 可用。"""
    try:
        result = operation(*args)
    except LightsailError as error:
        if error.status not in (403, 503):
            pulse(_NETWORK, state="error", reason="request_failed", generation=revision)
        raise
    pulse(_NETWORK, state="running", generation=revision)
    return result


@sensitive_variables()
def _client_for(account_id: int, version: int, region: str) -> tuple[LightsailClient, str]:
    revision = _require_cloud()
    account = LightsailAccount.objects.filter(pk=account_id, enabled=True, version=version).first()
    if not account:
        raise LightsailError(_STALE, 409)
    access = decrypt_text(account.access_key_ciphertext)
    secret = decrypt_text(account.secret_key_ciphertext)
    if not access or not secret:
        raise LightsailError("无法读取账号密钥，请检查加密配置或重新填写。", 409)

    def before_read():
        _require_cloud(revision)
        _check_scope(account_id, version)

    return LightsailClient(access, secret, region, before_read=before_read), revision


def catalog(account_id: int, version: int, region: str) -> dict:
    client, revision = _client_for(account_id, version, region)
    return _cloud_call(revision, client.catalog)


def instances(account_id: int, version: int, region: str) -> list[dict]:
    client, revision = _client_for(account_id, version, region)
    return _cloud_call(revision, client.instances)


def _check_catalog(catalog: dict, data: dict) -> None:
    image = next((row for row in catalog["blueprints"] if row["id"] == data["blueprint_id"]), None)
    plan = next((row for row in catalog["bundles"] if row["id"] == data["bundle_id"]), None)
    if (
        data["zone"] not in catalog["zones"] or not image or not plan
        or image["platform"] not in plan["platforms"] or image["min_power"] > plan["power"]
        or Decimal(str(plan["price"])) != data["price"]
    ):
        raise LightsailError("可用区、镜像、套餐或价格已变化，请刷新后重新确认。", 409)


def _digest(*values) -> str:
    return sha256(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest()


def _scope(account_id: int, version: int, region: str) -> str:
    return _digest(account_id, version, region)


def _check_scope(account_id: int, version: int) -> None:
    if not LightsailAccount.objects.filter(pk=account_id, version=version, enabled=True).exists():
        raise LightsailError(_STALE, 409)


def recent_operations(account_id: int, version: int, region: str) -> list[LightsailOperation]:
    """列表只读取同一账号版本、同一区域的本地记录，不逐台查询云端。"""
    _check_scope(account_id, version)
    history = LightsailOperation.objects.filter(scope_digest=_scope(account_id, version, region)).order_by(
        "-submitted_at", "-pk",
    )
    recent = list(history[:5])
    # 结果未知的占位不能被后续其他实例的记录挤出核对入口。
    unknown = history.filter(active_target__isnull=False, operation_id="", status="Unknown")
    return [*recent, *unknown.exclude(pk__in=[row.pk for row in recent])]


def can_release(row: LightsailOperation) -> bool:
    return bool(
        row.scope_digest and row.active_target and not row.operation_id
        and row.status == "Unknown" and row.reserved_until <= timezone.now()
    )


@retry_sqlite_write
@transaction.atomic
def release_unknown(
    account_id: int, request_id: UUID, *, region: str, version: int, confirm_name: str, operator_id: int,
) -> None:
    """只清除已由管理员核对的本地占位。保留原编号和未知状态，永不重放云端写入。"""
    reserve_sqlite_write(LightsailOperation.objects.filter(pk__isnull=True), "reserved_until")
    row = LightsailOperation.objects.select_for_update().filter(
        pk=request_id, scope_digest=_scope(account_id, version, region),
    ).first()
    if not row:
        raise LightsailError("此账号和区域下没有找到该操作，请核对原请求。", 404)
    if not get_user_model().objects.select_for_update().filter(
        pk=operator_id, is_active=True, is_staff=True, is_superuser=True,
    ).exists():
        raise LightsailError("当前账号无权操作 AWS 光帆。", 403)
    if not LightsailAccount.objects.select_for_update().filter(pk=account_id, enabled=True, version=version).exists():
        raise LightsailError(_STALE, 409)
    if row.instance_name != confirm_name:
        raise LightsailError("请完整输入原请求中的实例名。", 400)
    if row.operation_id or row.status != "Unknown":
        raise LightsailError("已有 AWS 操作编号，请查询原操作状态。", 409)
    if row.active_target is None:
        return
    if not can_release(row) or row.active_target != _digest(account_id, region, confirm_name):
        raise LightsailError(_BUSY, 409)
    row.active_target = None
    row.save(update_fields=["active_target"])


@retry_sqlite_write
def _record_observation(row: LightsailOperation, status: str) -> LightsailOperation:
    # 只允许向前推进。晚到的查询不能把终态改回执行中，也不能解除后来请求的占位。
    pending = LightsailOperation.objects.filter(pk=row.pk, operation_id=row.operation_id, status__in=_PENDING)
    if status == "Started":
        pending.filter(status="NotStarted").update(status=status)
    elif status in {"Succeeded", "Completed", "Failed"}:
        pending.update(status=status, reserved_until=timezone.now())
    row.refresh_from_db()
    return row


def _observe(row: LightsailOperation, account_id: int, version: int, client: LightsailClient, revision: str):
    result = _cloud_call(revision, client.operation, row.operation_id, row.action, row.instance_name)
    _check_scope(account_id, version)
    _require_cloud(revision)
    return _record_observation(row, result["status"])


def operation_status(account_id: int, request_id: UUID, *, region: str, version: int) -> LightsailOperation:
    """客户端只能用本地请求编号查证。操作编号和目标一律从原回执取得。"""
    # 本地未知结果和已确认的终态不访问 AWS。在途结果由 _client_for 校验联网许可。
    check_module()
    _check_scope(account_id, version)
    row = LightsailOperation.objects.filter(
        pk=request_id, scope_digest=_scope(account_id, version, region),
    ).first()
    if not row:
        raise LightsailError("此账号和区域下没有找到该操作，请核对原请求。", 404)
    if not row.operation_id or row.status not in _PENDING:
        return row
    client, revision = _client_for(account_id, version, region)
    return _observe(row, account_id, version, client, revision)


def _receipt(request_id, fingerprint):
    row = LightsailOperation.objects.filter(pk=request_id).first()
    if not row:
        return None
    if row.fingerprint != fingerprint:
        raise LightsailError("请求编号已用于其他操作，请重新确认。", 409)
    if not row.operation_id:
        raise LightsailError("该请求正在处理或结果未知，请刷新实例状态，勿重复提交。", 409)
    if row.status == "Failed":
        raise LightsailOperationFailed(row.operation_id)
    return {"operation_id": row.operation_id, "status": row.status}


def _previous_request(
    account_id: int, version: int, target: str, client: LightsailClient, revision: str,
) -> LightsailOperation | None:
    """超过占位期仍在执行的操作须先核对 AWS 终态，查询失败时不重复提交。"""
    row = LightsailOperation.objects.filter(active_target=target).first()
    if row is None:
        return None
    if row.reserved_until > timezone.now():
        raise LightsailError(_BUSY, 409)
    if row.scope_digest and not row.operation_id:
        raise LightsailError("原请求结果未知。请先在 AWS 控制台核实，再到最近操作中解除占用。", 409)
    if row.scope_digest and row.status in _PENDING:
        # 改账号名称或更新密钥不能绕过在途保护。只由当前客户端核对，不向新版账号展示旧回执。
        row = _observe(row, account_id, version, client, revision)
        if row.status in _PENDING:
            raise LightsailError(_BUSY, 409)
    return row


@retry_sqlite_write
def _reserve(
    account_id: int, data: dict, fingerprint: str, operator_id: int, revision: str,
    target: str, previous: LightsailOperation | None,
) -> None:
    # 从写语句开始，兼顾 SQLite 与 MySQL。预检期间被停用或换过凭据则不再提交。
    try:
        with transaction.atomic():
            # 只允许释放预检前已经核对的那一笔。新请求即使已经完成也要重新预检。
            if previous is not None:
                released = LightsailOperation.objects.filter(
                    pk=previous.pk, active_target=target, reserved_until=previous.reserved_until,
                    operation_id=previous.operation_id, status=previous.status,
                ).update(active_target=None)
                if not released:
                    raise LightsailError(_BUSY, 409)
            else:
                # SQLite 首次读账号前就取得写锁，避免并发确认都持有读快照再升级锁。
                reserve_sqlite_write(LightsailOperation.objects.filter(pk__isnull=True), "reserved_until")
            if not get_user_model().objects.select_for_update().filter(
                pk=operator_id, is_active=True, is_staff=True, is_superuser=True,
            ).exists():
                raise LightsailError("当前账号无权操作 AWS 光帆。", 403)
            if not LightsailAccount.objects.select_for_update().filter(
                pk=account_id, version=data["version"], enabled=True,
            ).exists():
                raise LightsailError(_STALE, 409)
            # 和网络开关写入串行化。占位提交后即视为在途，后续关网不会取消这笔操作。
            _require_cloud(revision, lock=True)
            submitted_at = timezone.now()
            LightsailOperation.objects.create(
                request_id=data["request_id"], fingerprint=fingerprint, active_target=target,
                scope_digest=_scope(account_id, data["version"], data["region"]),
                action=data.get("action", "create"), instance_name=data["name"], status="Unknown",
                submitted_at=submitted_at, reserved_until=submitted_at + _RESERVATION,
            )
    except IntegrityError:
        raise LightsailError(_BUSY, 409) from None


@retry_sqlite_write
def _save_result(request_id, result: dict) -> None:
    now = timezone.now()
    if not LightsailOperation.objects.filter(pk=request_id, operation_id="").update(
        operation_id=result["operation_id"], status=result["status"],
        reserved_until=now + _RESERVATION if result["status"] in _PENDING else now,
    ):
        raise LightsailError("未能保存 AWS 回执，请核对云端状态，勿重复提交。", 503)


def submit(account_id: int, data: dict, *, operator_id: int) -> dict:
    request_id = data["request_id"]
    fingerprint = _digest(account_id, data)
    receipt = _receipt(request_id, fingerprint)
    if receipt:
        return receipt

    client, revision = _client_for(account_id, data["version"], data["region"])
    name = data["name"]
    action = data.get("action")
    target = _digest(account_id, data["region"], name)
    previous = _previous_request(account_id, data["version"], target, client, revision)
    if action:
        instance = _cloud_call(revision, client.instance, name)
        if instance["identity"] != data["identity"] or instance["state"] not in _ALLOWED_STATES[action]:
            raise LightsailError("实例已更换或状态不允许此操作，请刷新后核对。", 409)
    else:
        _check_catalog(_cloud_call(revision, client.catalog), data)
        _cloud_call(revision, client.require_available_name, name)

    _reserve(account_id, data, fingerprint, operator_id, revision, target, previous)
    # 不在数据库事务内等待 AWS。崩溃或超时后保留占位，同一编号永不自动重发。
    try:
        if action:
            result = _cloud_call(revision, client.act, action, name)
        else:
            result = _cloud_call(revision, client.create, name, data["zone"], data["blueprint_id"], data["bundle_id"])
    except LightsailOperationFailed as exc:
        result = {"operation_id": exc.operation_id, "status": "Failed"}
    try:
        _save_result(request_id, result)
    except DatabaseError:
        raise LightsailError("AWS 已受理，但本地回执未确认，请核对云端状态，勿重复提交。", 503) from None
    if result["status"] == "Failed":
        raise LightsailOperationFailed(result["operation_id"])
    return result
