from django.http import HttpResponse, JsonResponse
from django.templatetags.static import static
from django.urls import reverse
from django.views.decorators.http import require_safe


@require_safe
def manifest(request):
    scope = reverse('employee_portal:home')
    return JsonResponse({
        'id': scope,
        'name': 'ERP UMKM',
        'short_name': 'ERP UMKM',
        'lang': 'id',
        'start_url': scope,
        'scope': scope,
        'display': 'standalone',
        'background_color': '#f3f6fc',
        'theme_color': '#f3f6fc',
        'icons': [
            {'src': static(f'core/icons/erp-umkm-{size}.png'), 'sizes': f'{size}x{size}', 'type': 'image/png'}
            for size in (192, 512)
        ],
    }, content_type='application/manifest+json')


@require_safe
def service_worker(request):
    # Private attendance pages and check-ins always use the network.
    # "jangan lupa absen" reminders arrive as push; a tap opens (or focuses) the portal home
    home = reverse('employee_portal:home')
    icon = static('core/icons/erp-umkm-192.png')
    return HttpResponse(
        "self.addEventListener('install', event => event.waitUntil(self.skipWaiting()));\n"
        "self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));\n"
        "self.addEventListener('push', event => {\n"
        "  let data; try { data = event.data && event.data.json(); } catch (e) { return; }\n"
        "  if (!data || data.kind !== 'opening' || typeof data.title !== 'string') return;\n"
        "  event.waitUntil(self.registration.showNotification(data.title.slice(0, 90), "
        f"{{ body: String(data.body || '').slice(0, 180), icon: '{icon}', tag: String(data.tag || 'opening').slice(0, 90) }}));\n"
        "});\n"
        "self.addEventListener('notificationclick', event => {\n"
        "  event.notification.close();\n"
        "  event.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(list => {\n"
        f"    const open = list.find(c => new URL(c.url).pathname.startsWith('{home}'));\n"
        f"    return open ? open.focus() : self.clients.openWindow('{home}');\n"
        "  }));\n"
        "});\n",
        content_type='application/javascript; charset=utf-8',
        headers={'Cache-Control': 'no-cache'},
    )
