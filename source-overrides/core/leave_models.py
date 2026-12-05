from django.db import models
from tenancy.models import BranchScopedModel


class LeaveRequest(BranchScopedModel):
    """An employee asks from the phone portal for days away; the owner approves and the days land in attendance."""
    KIND_CHOICES = [('off', 'Libur / cuti'), ('leave', 'Izin'), ('sick', 'Sakit')]
    STATUS_CHOICES = [('pending', 'Menunggu'), ('approved', 'Disetujui'), ('rejected', 'Ditolak'), ('cancelled', 'Dibatalkan')]

    employee = models.ForeignKey('core.Employee', on_delete=models.PROTECT, related_name='leave_requests', verbose_name='Karyawan')
    kind = models.CharField('Jenis', max_length=10, choices=KIND_CHOICES, default='off')
    start_date = models.DateField('Dari tanggal')
    end_date = models.DateField('Sampai tanggal')
    reason = models.CharField('Alasan', max_length=200, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='pending')
    decided_by = models.ForeignKey('auth.User', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-pk']
        constraints = [models.CheckConstraint(condition=models.Q(end_date__gte=models.F('start_date')), name='leave_range_valid')]

    def save(self, *args, **kwargs):
        self.branch_id = self.employee.branch_id
        return super().save(*args, **kwargs)

    @property
    def days(self):
        return (self.end_date - self.start_date).days + 1

    def dates(self):
        from datetime import timedelta
        return [self.start_date + timedelta(days=i) for i in range(self.days)]

    def __str__(self):
        return f'{self.employee.full_name} {self.get_kind_display()} {self.start_date}'
