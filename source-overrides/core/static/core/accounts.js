// Akun & password: show or hide a password field.
document.addEventListener('click', event => {
  const button = event.target.closest('[data-ac-eye]');
  if (!button) return;
  const input = document.getElementById(button.getAttribute('aria-controls'));
  if (!input) return;
  const show = input.type === 'password';
  input.type = show ? 'text' : 'password';
  button.textContent = show ? 'Sembunyikan' : 'Lihat';
  button.setAttribute('aria-pressed', String(show));
  input.focus({preventScroll: true});
});
