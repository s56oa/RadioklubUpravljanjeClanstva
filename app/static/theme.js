(() => {
  const root = document.documentElement;
  const key = 'clanstvo.theme';
  try {
    if (localStorage.getItem(key) === 'light') root.dataset.bsTheme = 'light';
  } catch {
    // Če je shramba blokirana, velja izbira le za trenutno stran.
  }

  document.addEventListener('DOMContentLoaded', () => {
    const button = document.querySelector('.theme-toggle');
    if (!button) return;
    function updateButton() {
      const dark = root.dataset.bsTheme === 'dark';
      button.setAttribute('aria-pressed', String(dark));
      button.title = dark ? 'Preklopi na svetlo temo' : 'Preklopi na temno temo';
    }

    updateButton();
    button.addEventListener('click', () => {
      root.dataset.bsTheme = root.dataset.bsTheme === 'dark' ? 'light' : 'dark';
      updateButton();
      document.dispatchEvent(new Event('themechange'));
      try {
        localStorage.setItem(key, root.dataset.bsTheme);
      } catch {
        // Brskalnik ne dovoljuje shranjevanja.
      }
    });
  });
})();
