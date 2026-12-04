(function () {
  'use strict';
  if (new URLSearchParams(location.search).get('embedded') !== '1' || window.parent === window) return;
  document.documentElement.classList.add('serial-embedded');
  try {
    var parentRoot = window.parent.document.documentElement;
    function theme() { document.documentElement.setAttribute('data-theme', parentRoot.getAttribute('data-theme') || ''); }
    theme();
    new MutationObserver(theme).observe(parentRoot, { attributes: true, attributeFilter: ['data-theme'] });
  } catch (e) { /* same-origin local sessions */ }
})();
