'use strict';
// "Pengingat absen": the employee turns on a push before batas hadir for this phone.
(function () {
  const card = document.querySelector('[data-portal-push]');
  if (!card || !('serviceWorker' in navigator) || !('PushManager' in window) || !('Notification' in window)) return;
  const button = card.querySelector('[data-push-toggle]');
  const text = card.querySelector('[data-push-text]');
  const csrf = card.querySelector('input[name=csrfmiddlewaretoken]').value;
  const intro = text.textContent;

  const key = raw => {
    const pad = '='.repeat((4 - raw.length % 4) % 4);
    const bin = atob((raw + pad).replace(/-/g, '+').replace(/_/g, '/'));
    return Uint8Array.from(bin, c => c.charCodeAt(0));
  };
  const registration = async () => {
    await navigator.serviceWorker.register(card.dataset.worker);
    return navigator.serviceWorker.ready;
  };
  const send = body => fetch(card.dataset.portalPush, {
    method: 'POST', credentials: 'same-origin',
    headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf}, body: JSON.stringify(body),
  }).then(async r => { if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || 'Gagal menyimpan.'); });

  const show = on => {
    card.classList.toggle('is-on', on);
    button.textContent = on ? 'Matikan' : 'Aktifkan';
    text.textContent = on ? 'Notifikasi muncul di HP ini sebelum batas hadir kalau kamu belum absen.' : intro;
  };

  registration().then(reg => reg.pushManager.getSubscription()).then(sub => {
    card.hidden = false;
    show(Boolean(sub) && Notification.permission === 'granted');
  }).catch(() => {});

  button.addEventListener('click', async () => {
    button.disabled = true;
    try {
      const reg = await registration();
      const current = await reg.pushManager.getSubscription();
      if (card.classList.contains('is-on') && current) {
        await send({endpoint: current.endpoint, remove: true});
        await current.unsubscribe();
        show(false);
        return;
      }
      if (await Notification.requestPermission() !== 'granted') {
        text.textContent = 'Izin notifikasi ditolak. Buka pengaturan situs di browser untuk mengizinkannya.';
        return;
      }
      const sub = current || await reg.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: key(card.dataset.key)});
      await send(sub.toJSON());
      show(true);
    } catch (error) {
      text.textContent = error.message || 'Pengingat belum bisa diaktifkan. Coba lagi.';
    } finally {
      button.disabled = false;
    }
  });
})();
