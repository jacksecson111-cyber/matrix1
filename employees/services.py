from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from audit.models import AuditLog
from .models import AttendanceRecord


@transaction.atomic
def confirm_attendance(*, record_id, company, user):
    record = AttendanceRecord.objects.select_for_update().select_related("employee").get(
        pk=record_id, company=company
    )
    if record.record_status == AttendanceRecord.RecordStatus.CONFIRMED:
        return record
    if record.record_status != AttendanceRecord.RecordStatus.DRAFT:
        raise ValidationError("حالة سجل الحضور غير صالحة.")
    record.record_status = AttendanceRecord.RecordStatus.CONFIRMED
    record.confirmed_by = user
    record.confirmed_at = timezone.now()
    record.save(update_fields=["record_status", "confirmed_by", "confirmed_at", "updated_at"])
    AuditLog.objects.create(
        company=company, user=user, action=AuditLog.Action.POST,
        entity_type="AttendanceRecord", object_id=str(record.pk),
        object_label=f"{record.employee.employee_number} — {record.work_date}",
        changes={
            "attendance_status": record.attendance_status,
            "work_date": record.work_date.isoformat(),
            "clock_in": record.clock_in.isoformat() if record.clock_in else None,
            "clock_out": record.clock_out.isoformat() if record.clock_out else None,
            "record_status": {"old": AttendanceRecord.RecordStatus.DRAFT, "new": AttendanceRecord.RecordStatus.CONFIRMED},
        },
        reason="اعتماد سجل الحضور والانصراف",
    )
    return record
