"""阅读签到与积分兑换。所有变动都随 Telegram 更新回执提交。"""

import secrets
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from django.core.signing import BadSignature, Signer
from django.db import transaction
from django.utils import timezone

from botcore.models import ReadingPointAccount, ReadingPointEntry, TelegramBot, TelegramUser
from botcore.tron.persistence import reserve_sqlite_write


BEIJING = ZoneInfo("Asia/Shanghai")
REDEEM_COST = 100
REDEEM_DAYS = 10
CONFIRM_SECONDS = 600


def reading_day(now: datetime) -> date:
    """签到和分享共用东八区凌晨四点日界。"""
    return (timezone.localtime(now, BEIJING) - timedelta(hours=4)).date()


def account_for(bot: TelegramBot, telegram_bot_id: int, user: TelegramUser) -> ReadingPointAccount:
    account, _ = ReadingPointAccount.objects.get_or_create(
        bot=bot, telegram_bot_id=telegram_bot_id, user=user,
    )
    return account


def _lock(account: ReadingPointAccount) -> ReadingPointAccount:
    rows = ReadingPointAccount.objects.filter(pk=account.pk)
    reserve_sqlite_write(rows, "version")
    return rows.select_for_update().get()


@transaction.atomic
def check_in(account: ReadingPointAccount) -> tuple[ReadingPointAccount, int, bool]:
    account = _lock(account)
    day = reading_day(timezone.now())
    prior = account.entries.filter(checkin_date=day).first()
    if prior:
        return account, prior.delta, False
    earned = secrets.randbelow(5) + 1
    account.points += earned
    account.version += 1
    account.save(update_fields=["points", "version"])
    account.entries.create(
        kind=ReadingPointEntry.Kind.CHECKIN, delta=earned, balance_after=account.points, checkin_date=day,
    )
    return account, earned, True


def _signer(account: ReadingPointAccount) -> Signer:
    # 只把签名和时间放到按钮里。变更积分后，同一余额版本的所有旧确认都会失效。
    return Signer(salt=(
        f"reading.redeem:{account.bot_id}:{account.telegram_bot_id}:{account.user_id}:"
        f"{account.pk}:{account.version}:{REDEEM_COST}:{REDEEM_DAYS}"
    ))


def confirmation(account: ReadingPointAccount, now: datetime) -> str:
    return _signer(account).sign(str(int(now.timestamp())))


def extended_expiry(account: ReadingPointAccount, now: datetime) -> datetime:
    return max(now, account.expires_at or now) + timedelta(days=REDEEM_DAYS)


@transaction.atomic
def redeem(account: ReadingPointAccount, token: str) -> tuple[ReadingPointAccount, bool]:
    account = _lock(account)
    now = timezone.now()
    try:
        age = now.timestamp() - int(_signer(account).unsign(token))
    except (BadSignature, ValueError):
        return account, False
    if not 0 <= age < CONFIRM_SECONDS or account.points < REDEEM_COST:
        return account, False
    account.expires_at = extended_expiry(account, now)
    account.points -= REDEEM_COST
    account.version += 1
    account.save(update_fields=["points", "version", "expires_at"])
    account.entries.create(
        kind=ReadingPointEntry.Kind.REDEEM, delta=-REDEEM_COST, balance_after=account.points,
        expires_at=account.expires_at,
    )
    return account, True
