// Analisis menu: tooltip ketuk untuk layar sentuh dan urutkan otomatis.
(function () {
  function init() {
    var tip = document.querySelector('.ms-tip');
    var active = null;
    var timer = null;

    function show(el) {
      if (!tip) return;
      if (active) active.classList.remove('is-active');
      active = el;
      el.classList.add('is-active');
      tip.textContent = el.getAttribute('data-tip');
      tip.hidden = false;
      clearTimeout(timer);
      timer = setTimeout(hide, 4000);
    }

    function hide() {
      if (tip) tip.hidden = true;
      if (active) active.classList.remove('is-active');
      active = null;
    }

    document.addEventListener('click', function (event) {
      var el = event.target.closest && event.target.closest('.menu-sales [data-tip]');
      if (el) { show(el); } else { hide(); }
    });
    document.addEventListener('keydown', function (event) {
      var el = document.activeElement;
      if ((event.key === 'Enter' || event.key === ' ') && el && el.hasAttribute && el.hasAttribute('data-tip')) {
        event.preventDefault();
        show(el);
      } else if (event.key === 'Escape') {
        hide();
      }
    });

    document.querySelectorAll('.menu-sales select[data-autosubmit]').forEach(function (select) {
      select.addEventListener('change', function () { select.form.submit(); });
    });
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
