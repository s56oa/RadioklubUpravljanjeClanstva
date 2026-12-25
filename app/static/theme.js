(() => {
  const root = document.documentElement;
  const key = 'clanstvo.theme';
  const sistem = window.matchMedia('(prefers-color-scheme: dark)');
  let izbira = null;
  try {
    const shranjena = localStorage.getItem(key);
    if (shranjena === 'light' || shranjena === 'dark') izbira = shranjena;
  } catch {
    // Če je shramba blokirana, velja izbira le za trenutno stran.
  }
  // Brez ročne izbire tema sledi nastavitvi naprave.
  root.dataset.bsTheme = izbira || (sistem.matches ? 'dark' : 'light');

  document.addEventListener('DOMContentLoaded', () => {
    const button = document.querySelector('.theme-toggle');
    if (!button) return;
    function updateButton() {
      const dark = root.dataset.bsTheme === 'dark';
      button.setAttribute('aria-pressed', String(dark));
      button.title = dark ? 'Preklopi na svetlo temo' : 'Preklopi na temno temo';
    }

    function nastaviTemo(tema) {
      root.dataset.bsTheme = tema;
      updateButton();
      document.dispatchEvent(new Event('themechange'));
    }

    updateButton();
    sistem.addEventListener('change', () => {
      if (!izbira) nastaviTemo(sistem.matches ? 'dark' : 'light');
    });
    button.addEventListener('click', () => {
      izbira = root.dataset.bsTheme === 'dark' ? 'light' : 'dark';
      nastaviTemo(izbira);
      try {
        localStorage.setItem(key, izbira);
      } catch {
        // Brskalnik ne dovoljuje shranjevanja.
      }
    });
  });
})();
