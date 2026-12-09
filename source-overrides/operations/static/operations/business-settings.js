// Pengaturan usaha: live identity preview, keyword field only for keyword mode,
// what a platform pays out per Rp100.000, and copy buttons for a new POS token.
(() => {
  const form = document.querySelector('.st-form');
  if (!form) return;
  const rp = (n) => 'Rp' + Math.round(n).toLocaleString('id-ID');

  const preview = form.querySelector('[data-st-preview]');
  const field = (name) => form.querySelector(`[name="${name}"]`);
  const name = field('name'), tagline = field('tagline'), address = field('address'), phone = field('phone');
  const paint = () => {
    if (!preview) return;
    const title = (name && name.value.trim()) || 'Nama usaha';
    preview.querySelector('[data-st-name]').textContent = title;
    preview.querySelector('[data-st-initial]').textContent = title.charAt(0).toUpperCase();
    preview.querySelector('[data-st-tagline]').textContent = tagline ? tagline.value.trim() : '';
    preview.querySelector('[data-st-contact]').textContent =
      [address && address.value.trim(), phone && phone.value.trim()].filter(Boolean).join(' · ');
  };
  [name, tagline, address, phone].forEach((el) => el && el.addEventListener('input', paint));

  const mode = field('pos_count_mode');
  const keywords = form.querySelector('[data-st-keywords]');
  const toggle = () => {
    if (!mode || !keywords) return;
    keywords.hidden = mode.value !== 'keyword' && !keywords.classList.contains('has-error');
  };
  if (mode) mode.addEventListener('change', toggle);
  toggle();

  form.querySelectorAll('[data-st-channel]').forEach((row) => {
    const voucher = row.querySelector('[name$="-voucher_rate"]');
    const fee = row.querySelector('[name$="-commission_rate"]');
    const out = row.querySelector('[data-st-net]');
    const calc = () => {
      const v = Math.min(Math.max(parseFloat(voucher.value) || 0, 0), 100);
      const c = Math.min(Math.max(parseFloat(fee.value) || 0, 0), 100);
      const left = 100000 - 100000 * v / 100;
      const net = left - left * c / 100;
      out.innerHTML = v || c
        ? `Dari pesanan <b>Rp100.000</b> kamu terima <b>${rp(net)}</b>`
        : 'Tanpa potongan, pesanan diterima utuh';
    };
    [voucher, fee].forEach((el) => el && el.addEventListener('input', calc));
    if (voucher && fee && out) calc();
  });

  document.querySelectorAll('[data-st-copy]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const text = btn.parentElement.querySelector('[data-st-copy-src]').textContent.trim();
      try {
        await navigator.clipboard.writeText(text);
        btn.textContent = 'Tersalin';
      } catch {
        const range = document.createRange();
        range.selectNodeContents(btn.parentElement.querySelector('[data-st-copy-src]'));
        getSelection().removeAllRanges();
        getSelection().addRange(range);
        btn.textContent = 'Tekan salin';
      }
      setTimeout(() => { btn.textContent = 'Salin'; }, 2000);
    });
  });
})();
