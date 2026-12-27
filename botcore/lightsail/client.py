"""隔离各账号的 Lightsail 会话，只暴露管理页需要的字段。"""

import os
from collections.abc import Callable
from contextlib import contextmanager
from datetime import UTC
from functools import cache
from hashlib import sha256

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError, ConnectTimeoutError, ReadTimeoutError
from botocore.parsers import ResponseParserError
from botocore.session import Session


class LightsailError(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


class LightsailOperationFailed(LightsailError):
    """AWS 明确返回了与请求匹配的失败回执，只保留可供核对的操作编号。"""

    def __init__(self, operation_id: str):
        super().__init__("AWS 报告操作失败，请在 AWS 控制台核对原因。", 409)
        self.operation_id = operation_id


@contextmanager
def _aws_errors():
    # SDK 异常和 AWS 操作详情可能包含访问密钥 ID、签名、账号和资源标识。
    try:
        yield
    except ClientError as error:
        code = error.response.get("Error", {}).get("Code")
        if code in {"NotFoundException", "OperationFailureException"}:
            raise LightsailError("AWS 资源不存在或状态不允许此操作，请刷新后核对。", 409) from None
        if code in {"Throttling", "ThrottlingException", "TooManyRequestsException"}:
            raise LightsailError("AWS 请求过于频繁，请稍后刷新。", 429) from None
        if code in {"InvalidInputException", "InvalidParameterValue"}:
            raise LightsailError("AWS 不接受本次参数，请检查名称、可用区及套餐。", 400) from None
        if code in {
            "AccessDeniedException", "AccessDenied", "UnauthenticatedException", "InvalidClientTokenId",
            "UnrecognizedClientException", "InvalidSignatureException", "SignatureDoesNotMatch", "ExpiredToken",
        }:
            raise LightsailError("AWS 拒绝访问，请检查账号密钥及 Lightsail 权限。") from None
        raise LightsailError("AWS 服务异常，请先刷新并核对实例状态。") from None
    except (ReadTimeoutError, ConnectTimeoutError, TimeoutError):
        raise LightsailError("AWS 请求超时，结果未知，请先刷新并核对实例状态。", 504) from None
    except (BotoCoreError, OSError):
        raise LightsailError("无法确认 AWS 请求结果，请检查网络并刷新实例状态。") from None
    except (ResponseParserError, KeyError, TypeError, ValueError, AttributeError):
        raise LightsailError("AWS 响应不完整，请先刷新并核对实例状态。") from None


def _session() -> boto3.Session:
    # 禁止从运行主机的配置文件加载其他账号信息。每次请求单独建立会话。
    core = Session(session_vars={
        "profile": (None, None, None, None),
        "config_file": (None, None, os.devnull, None),
        "credentials_file": (None, None, os.devnull, None),
    })
    return boto3.Session(botocore_session=core)


@cache
def _region_names() -> tuple[str, ...]:
    with _aws_errors():
        return tuple(_session().get_available_regions("lightsail", partition_name="aws"))


def available_regions() -> list[str]:
    return list(_region_names())


def _instance(data: dict) -> dict:
    if not data.get("name") or not data.get("arn") or not data.get("createdAt"):
        raise LightsailError("AWS 未返回完整的实例身份，请刷新。")
    created_at = data["createdAt"].astimezone(UTC).isoformat()
    # 名称可复用，按云端标识和创建时间识别同名重建的实例。
    identity = sha256(f"{data['arn']}\n{created_at}".encode()).hexdigest()
    return {
        "name": data["name"],
        "state": data["state"]["name"],
        "zone": data["location"]["availabilityZone"],
        "blueprint_id": data.get("blueprintId", ""),
        "bundle_id": data.get("bundleId", ""),
        "public_ip": data.get("publicIpAddress", ""),
        "private_ip": data.get("privateIpAddress", ""),
        "created_at": created_at,
        "identity": identity,
    }


_OPERATION_TYPES = {
    "create": "CreateInstance", "start": "StartInstance", "stop": "StopInstance",
    "reboot": "RebootInstance", "delete": "DeleteInstance",
}
_TERMINAL = {"Completed", "Succeeded", "Failed"}


def _checked_operation(op: dict, name: str, action: str, region: str, operation_id: str | None = None) -> dict:
    """初次回执可能省略动作，后续查证必须匹配原操作编号和动作。"""
    identifier = op.get("id")
    status = op.get("status")
    expected_type = _OPERATION_TYPES[action]
    location = op.get("location", {})
    if (
        not isinstance(identifier, str) or not identifier.strip() or len(identifier) > 128
        or (operation_id is not None and identifier != operation_id)
        or op.get("resourceType") != "Instance" or op.get("resourceName") != name
        or op.get("operationType", expected_type if operation_id is None else None) != expected_type
        or location.get("regionName", region) != region
        or status not in _TERMINAL | {"NotStarted", "Started"}
        or ("isTerminal" in op and op["isTerminal"] is not (status in _TERMINAL))
        or (status != "Failed" and (op.get("errorCode") or op.get("errorDetails")))
    ):
        raise LightsailError("AWS 操作记录与请求不符或状态不明确，请核对云端状态。")
    return {"operation_id": identifier, "status": status}


def _operation(response: dict, name: str, action: str, region: str) -> dict:
    operations = response["operations"]
    if any(
        op.get("resourceType") != "Instance" and (op.get("status") == "Failed" or op.get("errorCode"))
        for op in operations
    ):
        raise LightsailError("AWS 报告操作失败，请先刷新并核对实例状态。")
    instances = [op for op in operations if op.get("resourceType") == "Instance"]
    if len(instances) != 1:
        raise LightsailError("AWS 未返回唯一的实例操作记录，请先刷新并核对实例状态。")
    result = _checked_operation(instances[0], name, action, region)
    if result["status"] == "Failed":
        raise LightsailOperationFailed(result["operation_id"])
    return result


class LightsailClient:
    @_aws_errors()
    def __init__(
        self, access_key_id: str, secret_access_key: str, region: str, *, before_read: Callable[[], object],
    ):
        if not access_key_id or not secret_access_key:
            raise LightsailError("请重新配置 AWS 密钥。", 400)
        if region not in available_regions():
            raise LightsailError("请选择有效的 Lightsail 区域。", 400)
        self.region = region
        self._before_read = before_read
        self._client = _session().client(
            "lightsail",
            region_name=region,
            aws_access_key_id=access_key_id,
            aws_secret_access_key=secret_access_key,
            verify=True,
            config=Config(
                ignore_configured_endpoint_urls=True,
                connect_timeout=3,
                read_timeout=8,
                retries={"mode": "standard", "total_max_attempts": 1},
            ),
        )

    def _items(self, method: str, key: str, **params):
        # 目录与列表可能发起多次请求。每次翻页前重新核对许可，不返回不完整的列表。
        self._before_read()
        for page in self._client.get_paginator(method).paginate(**params):
            yield from page[key]
            if page.get("nextPageToken"):
                self._before_read()

    @_aws_errors()
    def instances(self) -> list[dict]:
        return [_instance(row) for row in self._items("get_instances", "instances")]

    @_aws_errors()
    def instance(self, name: str) -> dict:
        self._before_read()
        row = _instance(self._client.get_instance(instanceName=name)["instance"])
        if row["name"] != name:
            raise LightsailError("AWS 返回的实例名称不匹配，请刷新。")
        return row

    @_aws_errors()
    def require_available_name(self, name: str) -> None:
        self._before_read()
        try:
            self._client.get_instance(instanceName=name)
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "NotFoundException":
                return
            raise
        raise LightsailError("该区域已存在同名实例，请刷新列表并更换名称。", 409)

    @_aws_errors()
    def operation(self, operation_id: str, action: str, name: str) -> dict:
        if action not in _OPERATION_TYPES or not isinstance(operation_id, str) or not operation_id.strip():
            raise LightsailError("光帆操作类型或编号无效。", 400)
        self._before_read()
        op = self._client.get_operation(operationId=operation_id)["operation"]
        return _checked_operation(op, name, action, self.region, operation_id)

    @_aws_errors()
    def catalog(self) -> dict:
        self._before_read()
        regions = self._client.get_regions(includeAvailabilityZones=True)["regions"]
        zones = [
            zone["zoneName"]
            for region in regions if region["name"] == self.region
            for zone in region["availabilityZones"] if zone["state"] == "available"
        ]
        blueprints = [
            {
                "id": item["blueprintId"], "name": item["name"], "platform": item["platform"],
                "version": item.get("version", ""), "min_power": item["minPower"],
            }
            for item in self._items("get_blueprints", "blueprints", includeInactive=False)
            if item.get("isActive") and not item.get("appCategory")
            and item.get("platform") in {"LINUX_UNIX", "WINDOWS"}
        ]
        bundles = [
            {
                "id": item["bundleId"], "price": item["price"], "ram_gb": item["ramSizeInGb"],
                "cpu": item["cpuCount"], "disk_gb": item["diskSizeInGb"], "power": item["power"],
                "transfer_gb": item["transferPerMonthInGb"], "platforms": item["supportedPlatforms"],
            }
            for item in self._items("get_bundles", "bundles", includeInactive=False)
            if item.get("isActive") and item.get("publicIpv4AddressCount") == 1
            and not item.get("supportedAppCategories")
            and not any(tag in item["bundleId"] for tag in ("_high_cpu_", "_high_memory_"))
        ]
        return {
            "zones": sorted(zones),
            "blueprints": blueprints,
            "bundles": sorted(bundles, key=lambda item: item["price"]),
        }

    @_aws_errors()
    def create(self, name: str, zone: str, blueprint_id: str, bundle_id: str) -> dict:
        return _operation(self._client.create_instances(
            instanceNames=[name],
            availabilityZone=zone,
            blueprintId=blueprint_id,
            bundleId=bundle_id,
            ipAddressType="dualstack",
        ), name, "create", self.region)

    @_aws_errors()
    def act(self, action: str, name: str) -> dict:
        method = {
            "start": self._client.start_instance,
            "stop": self._client.stop_instance,
            "reboot": self._client.reboot_instance,
            "delete": self._client.delete_instance,
        }.get(action)
        if method is None:
            raise LightsailError("不支持的 Lightsail 操作。", 400)
        return _operation(method(instanceName=name), name, action, self.region)
