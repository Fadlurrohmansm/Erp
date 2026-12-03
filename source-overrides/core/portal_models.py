from django.conf import settings
from django.db import models


class EmployeePortalAccount(models.Model):
    employee = models.OneToOneField(
        'core.Employee', on_delete=models.PROTECT, related_name='portal_account',
    )
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='employee_portal_account',
    )


class EmployeeCheckIn(models.Model):
    attendance = models.OneToOneField(
        'core.Attendance', on_delete=models.CASCADE, related_name='portal_check_in',
    )
    SOURCE_CHOICES = [('portal', 'Portal karyawan'), ('pos', 'Sayank POS')]

    # empty for a POS check-in: the employee used the shop's POS phone, not their portal account
    account = models.ForeignKey(EmployeePortalAccount, on_delete=models.PROTECT, null=True, blank=True)
    source = models.CharField(max_length=10, choices=SOURCE_CHOICES, default='portal')
    recorded_at = models.DateTimeField()
    punctuality_cutoff = models.TimeField(null=True, blank=True)
    previous_punctual = models.BooleanField(null=True, blank=True)
    # empty when the POS phone could not read its location (the check-in itself is never blocked)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    accuracy = models.DecimalField(max_digits=9, decimal_places=2, null=True, blank=True)
    device_label = models.CharField(max_length=110, blank=True)

    @property
    def has_location(self):
        return self.latitude is not None and self.longitude is not None

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(latitude__gte=-90, latitude__lte=90),
                name='employee_checkin_latitude_range',
            ),
            models.CheckConstraint(
                condition=models.Q(longitude__gte=-180, longitude__lte=180),
                name='employee_checkin_longitude_range',
            ),
            models.CheckConstraint(
                condition=models.Q(accuracy__gte=0),
                name='employee_checkin_accuracy_nonnegative',
            ),
        ]


class AttendancePushSubscription(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    endpoint = models.URLField(max_length=800, unique=True)
    p256dh = models.CharField(max_length=100)
    auth = models.CharField(max_length=100)
