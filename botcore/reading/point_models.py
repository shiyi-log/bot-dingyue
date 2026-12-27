"""阅读积分和兑换的订阅按机器人实际身份独立记账，不使用商城储值余额。"""

from django.db import models
from django.db.models import Q


class ReadingPointAccount(models.Model):
    bot = models.ForeignKey("botcore.TelegramBot", on_delete=models.CASCADE)
    telegram_bot_id = models.PositiveBigIntegerField()
    user = models.ForeignKey("botcore.TelegramUser", on_delete=models.CASCADE)
    points = models.PositiveBigIntegerField(default=0)
    expires_at = models.DateTimeField(null=True, blank=True)
    version = models.PositiveBigIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["bot", "telegram_bot_id", "user"], name="reading_point_owner"),
            models.CheckConstraint(condition=Q(telegram_bot_id__gt=0, version__gt=0), name="reading_point_identity"),
        ]


class ReadingPointEntry(models.Model):
    class Kind(models.TextChoices):
        CHECKIN = "checkin", "签到"
        REDEEM = "redeem", "兑换"

    account = models.ForeignKey(ReadingPointAccount, on_delete=models.CASCADE, related_name="entries")
    kind = models.CharField(max_length=8, choices=Kind.choices)
    delta = models.SmallIntegerField()
    balance_after = models.PositiveBigIntegerField()
    checkin_date = models.DateField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-pk"]
        constraints = [
            # 仅签到写入业务日。兑换的业务日为空，同一天可用不同的有效确认续订多次。
            models.UniqueConstraint(fields=["account", "checkin_date"], name="reading_one_checkin_per_day"),
            models.CheckConstraint(
                condition=Q(kind="checkin", checkin_date__isnull=False, expires_at__isnull=True, delta__range=(1, 5))
                | Q(kind="redeem", checkin_date__isnull=True, expires_at__isnull=False, delta=-100),
                name="reading_valid_point_change",
            ),
        ]
