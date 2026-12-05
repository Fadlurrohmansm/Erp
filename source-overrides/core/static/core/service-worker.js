// Enables installation without caching private ERP pages or data.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));

const ICON = '/static/core/icons/icon-192.png';
const ATTENDANCE_PATH = /^\/attendance\/notifikasi\/\d+\/lokasi\/$/;
// POS notifications open the sales list or one sale
const POS_PATH = /^\/sales\/(\d+\/)?$/;
// Leave requests open the day-off schedule
const LEAVE_PATH = /^\/libur\/$/;
const text = (value, max) => (typeof value === 'string' ? value.slice(0, max) : '');

self.addEventListener('push', event => {
  if (!event.data) return;
  let data;
  try {
    data = event.data.json();
  } catch {
    return;
  }
  if (data && (data.kind === 'pos' || data.kind === 'leave')) {
    const title = text(data.title, 90);
    if (!title || !(data.kind === 'pos' ? POS_PATH : LEAVE_PATH).test(data.path)) return;
    event.waitUntil(self.registration.showNotification(title, {
      body: text(data.body, 180),
      icon: ICON,
      tag: text(data.tag, 90) || undefined,
      data: {path: data.path},
    }));
    return;
  }
  if (!Number.isSafeInteger(data.checkIn) || data.path !== `/attendance/notifikasi/${data.checkIn}/lokasi/`) return;
  const name = typeof data.name === 'string' && data.name ? data.name.slice(0, 80) : '';
  const device = typeof data.device === 'string' && data.device ? `Perangkat: ${data.device}. ` : '';
  event.waitUntil(self.registration.showNotification(name ? `${name} absen masuk` : 'Absensi karyawan', {
    body: `${device}Ketuk untuk buka lokasi di Google Maps.`,
    icon: ICON,
    tag: `attendance-${data.checkIn}`,
    data: {path: data.path},
  }));
});

self.addEventListener('notificationclick', event => {
  event.notification.close();
  const path = event.notification.data?.path;
  if (typeof path === 'string' && (ATTENDANCE_PATH.test(path) || POS_PATH.test(path) || LEAVE_PATH.test(path))) {
    event.waitUntil(self.clients.openWindow(new URL(path, self.location.origin).href));
  }
});
