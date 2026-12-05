from django.core.validators import MaxValueValidator
from django.db import models


class OpeningReminder(models.Model):
    """How long before the branch's batas hadir the "absen & mulai shift" reminder goes out. 0 turns it off."""
    branch = models.OneToOneField('tenancy.Branch', on_delete=models.CASCADE, related_name='opening_reminder')
    minutes_before = models.PositiveSmallIntegerField('Kirim pengingat', default=30, validators=[MaxValueValidator(180)])

    DEFAULT_MINUTES = 30


class OpeningReminderLog(models.Model):
    """One row per branch per day once the reminder went out, so restarts and extra workers never send twice."""
    branch = models.ForeignKey('tenancy.Branch', on_delete=models.CASCADE)
    date = models.DateField()
    sent_at = models.DateTimeField(auto_now_add=True)
    pos_devices = models.PositiveSmallIntegerField(default=0)
    employees = models.PositiveSmallIntegerField(default=0)
    test = models.BooleanField(default=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['branch', 'date'], condition=models.Q(test=False), name='one_opening_reminder_per_day')]
