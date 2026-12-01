"""Token-protected endpoint so a phone Shortcut can send a ShopeeFood export straight to the ERP.

POST /api/impor-pesanan/  with header  Authorization: Bearer <ERP_IMPORT_TOKEN>
Body: the .xlsx file (raw body, or multipart field "file"). Disabled when ERP_IMPORT_TOKEN is unset.
"""
import hmac
import os

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .models import BusinessSettings
from .platform_orders import import_all_branches, parse_platform_xlsx, rupiah

MAX_BYTES = 2 * 1024 * 1024


def _reply(ok, message, status=200, **extra):
    return JsonResponse({'ok': ok, 'message': message, **extra}, status=status,
                        json_dumps_params={'ensure_ascii': False})


@csrf_exempt
@require_POST
def import_platform_orders(request):
    expected = os.environ.get('ERP_IMPORT_TOKEN', '')
    given = request.headers.get('Authorization', '').removeprefix('Bearer ').strip()
    if len(expected) < 24 or not hmac.compare_digest(given.encode(), expected.encode()):
        return _reply(False, 'Token impor tidak valid.', 403)
    upload = request.FILES.get('file')
    if upload is not None:
        if upload.size > MAX_BYTES:
            return _reply(False, 'File maksimal 2 MB.', 400)
        raw, filename = upload.read(), upload.name
    else:
        raw = request.body
        filename = request.headers.get('X-Filename', 'impor-otomatis.xlsx')
    if not raw or len(raw) > MAX_BYTES:
        return _reply(False, 'File kosong atau lebih dari 2 MB.', 400)
    config = BusinessSettings.objects.filter(pk=1).first()
    rate = config.import_hpp_rate if config else None
    user = get_user_model().objects.filter(is_superuser=True, is_active=True).order_by('pk').first()
    if user is None:
        return _reply(False, 'Belum ada akun admin di ERP.', 500)
    try:
        result = import_all_branches(parse_platform_xlsx(raw), filename, user, rate)
    except ValidationError as exc:
        return _reply(False, '; '.join(exc.messages), 400)
    count, net = result['order_count'], result['net_revenue']
    message = (f'{count} pesanan masuk ERP, pendapatan bersih {rupiah(net)}.' if count
               else 'Tidak ada pesanan baru; semua sudah tercatat.')
    return _reply(True, message, details=result['lines'], order_count=count, net_revenue=str(net))
