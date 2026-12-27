import re
from collections import defaultdict, deque

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils.text import slugify

from botcore.db_retry import retry_sqlite_write
from botcore.models import TelegramBot, TelegramBotButton, TelegramBotButtonPreset
from botcore.modules import module_enabled
from botcore.tron.persistence import reserve_sqlite_write


MAX_BUTTON_ROW = 20
MAX_BUTTON_POSITION = 8


def lock_button_bots(*bot_ids: int) -> set[int]:
    """同一机器人下的层级变动串行执行，移交时按主键顺序锁定双方。"""
    bots = TelegramBot.objects.filter(pk__in=bot_ids).order_by("pk")
    reserve_sqlite_write(bots, "updated_at")
    return set(bots.select_for_update().values_list("pk", flat=True))


def _reading_slots(occupied: set[tuple[int, int]], count: int) -> list[tuple[int, int]]:
    """优先在最后一行下方每行添加两个按钮；末尾不足时，依次利用空行和空位。"""
    used_rows = {row for row, _ in occupied}
    last = max(used_rows, default=0)
    rows = range(1, MAX_BUTTON_ROW + 1)
    empty = [row for row in rows if row not in used_rows]
    if len(empty) * 2 >= count:
        trailing = [row for row in empty if row > last]
        selected = trailing if len(trailing) * 2 >= count else empty
        return [(row, col) for row in selected for col in (1, 2)][:count]
    slots = [(row, col) for row in rows for col in range(1, MAX_BUTTON_POSITION + 1) if (row, col) not in occupied]
    if len(slots) < count:
        raise ValidationError("一级底部键盘空位不足，请先调整布局或移走按钮。")
    return slots[:count]


@retry_sqlite_write
@transaction.atomic
def add_reading_keyboard(bot_id: int) -> tuple[int, int]:
    """只在用户主动添加时补齐底部功能，已停用、改名或移至子菜单的配置均保留。"""
    from botcore.bot.button_presets import READING_BUTTONS

    if not lock_button_bots(bot_id):
        raise TelegramBot.DoesNotExist
    if not module_enabled("reading"):
        raise PermissionDenied("请先在模块管理中开启 Telegram 限时阅读及其依赖。")
    keyboard = TelegramBotButton.objects.filter(bot_id=bot_id, placement=TelegramBotButton.Placement.KEYBOARD)
    existing = set(keyboard.filter(module__in=READING_BUTTONS).values_list("module", flat=True))
    missing = [module for module in READING_BUTTONS if module not in existing]
    if not missing:
        return 0, len(existing)
    conflict = keyboard.filter(
        enabled=True, text__in=[module.label for module in missing],
    ).values_list("text", flat=True).first()
    if conflict:
        raise ValidationError(f"底部键盘已有「{conflict}」，请先改名或逐个添加阅读按钮。")
    occupied = set(keyboard.filter(parent=None).values_list("row", "position"))
    slots = _reading_slots(occupied, len(missing))
    additions = [
        TelegramBotButton(
            bot_id=bot_id, placement=TelegramBotButton.Placement.KEYBOARD, module=module, text=module.label,
            row=row, position=position,
        )
        for module, (row, position) in zip(missing, slots, strict=True)
    ]
    for button in additions:
        button.clean()
    TelegramBotButton.objects.bulk_create(additions)
    return len(additions), len(existing)


@transaction.atomic
def save_button_preset(
    *, bot: TelegramBot, text: str, callback_text: str, url: str,
) -> tuple[TelegramBotButtonPreset, bool]:
    """同一机器人下的相同请求可重放，避免覆盖已保存的同名预设。"""
    if not lock_button_bots(bot.pk):
        raise ValidationError({"bot": "机器人已删除，请刷新后重试。"})
    preset, created = TelegramBotButtonPreset.objects.get_or_create(
        bot=bot, text=text, defaults={"callback_text": callback_text, "url": url},
    )
    if preset.callback_text != callback_text or preset.url != url:
        raise ValidationError({"text": "该机器人已保存同名预设，请更换按钮文字。"})
    return preset, created


def clone_bot(
    source: TelegramBot, *, requested_name: str, requested_env_var: str,
) -> TelegramBot:
    """在同一事务内复制欢迎配置、消息按钮和底部键盘。"""
    if not requested_name:
        suffix = " 副本"
        name_limit = TelegramBot._meta.get_field("name").max_length
        requested_name = source.name[:name_limit - len(suffix)] + suffix
    with transaction.atomic():
        # 预设和按钮分批读取，复制期间避免预设刚被创建并放置到源机器人。
        if not lock_button_bots(source.pk):
            raise ValidationError({"bot": "机器人已删除，请刷新后重试。"})
        clone = TelegramBot.objects.create(
            name=requested_name,
            username="",
            telegram_id=None,
            token_env_var=requested_env_var or _next_clone_env_var(source),
            enabled=False,
            welcome_enabled=source.welcome_enabled,
            welcome_message=source.welcome_message,
            reply_keyboard_visible=source.reply_keyboard_visible,
            inline_buttons_visible=source.inline_buttons_visible,
            clone_enabled=source.clone_enabled,
            cloned_from=source,
        )
        _clone_buttons(source, clone)
    return clone


def _clone_buttons(source: TelegramBot, clone: TelegramBot) -> None:
    """按父子关系复制同一次查询的结果，允许父按钮建得比子按钮晚。"""
    presets = list(source.button_presets.all())
    TelegramBotButtonPreset.objects.bulk_create([
        TelegramBotButtonPreset(bot=clone, text=item.text, callback_text=item.callback_text, url=item.url)
        for item in presets
    ])
    # MySQL 批量写入后按同一机器人内唯一的预设文字取回主键。
    copied_ids = dict(clone.button_presets.values_list("text", "pk")) if presets else {}
    preset_ids = {item.pk: copied_ids[item.text] for item in presets}
    children = defaultdict(list)
    for button in source.buttons.all():
        if button.preset_id is not None and button.preset_id not in preset_ids:
            raise ValidationError({"preset": "原机器人的预设入口归属异常，请修复后再克隆。"})
        children[button.parent_id].append(button)

    pending = deque([(None, None)])
    leaves = []
    while pending:
        source_id, clone_id = pending.popleft()
        for button in children.pop(source_id, []):
            copied = TelegramBotButton(
                bot=clone, parent_id=clone_id,
                preset_id=preset_ids.get(button.preset_id),
                text=button.text,
                callback_text=button.callback_text,
                submenu=button.submenu,
                url=button.url,
                module=button.module,
                placement=button.placement,
                row=button.row,
                position=button.position,
                enabled=button.enabled,
            )
            if button.pk in children:
                # MySQL 批量创建不返回主键。仅需为有子项的按钮单独取回新主键。
                copied.save(force_insert=True)
                pending.append((button.pk, copied.pk))
            else:
                leaves.append(copied)
    if children:
        raise ValidationError({"parent": "原机器人的按钮层级不完整，请修复后再克隆。"})
    TelegramBotButton.objects.bulk_create(leaves)


def _next_clone_env_var(source: TelegramBot) -> str:
    base = slugify(source.name).replace("-", "_").upper() or "BOT"
    base = re.sub(r"[^A-Z0-9_]", "_", base)[:42].strip("_") or "BOT"
    index = 1
    while True:
        candidate = f"{base}_CLONE_{source.pk}_{index}"
        if not TelegramBot.objects.filter(token_env_var=candidate).exists():
            return candidate
        index += 1
