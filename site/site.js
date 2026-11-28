(() => {
  const tabs = [...document.querySelectorAll('[data-example]')];
  const panels = [...document.querySelectorAll('[role="tabpanel"]')];
  const select = (tab, focus = false) => {
    tabs.forEach(candidate => {
      const active = candidate === tab;
      candidate.setAttribute('aria-selected', String(active));
      candidate.tabIndex = active ? 0 : -1;
    });
    panels.forEach(panel => { panel.hidden = panel.id !== `example-${tab.dataset.example}`; });
    if (focus) tab.focus();
  };
  tabs.forEach((tab, index) => {
    tab.addEventListener('click', () => select(tab));
    tab.addEventListener('keydown', event => {
      let target;
      if (event.key === 'ArrowRight') target = tabs[(index + 1) % tabs.length];
      if (event.key === 'ArrowLeft') target = tabs[(index - 1 + tabs.length) % tabs.length];
      if (event.key === 'Home') target = tabs[0];
      if (event.key === 'End') target = tabs[tabs.length - 1];
      if (target) { event.preventDefault(); select(target, true); }
    });
  });
  const copy = document.querySelector('.copy-button');
  const status = document.querySelector('#copy-status');
  copy.addEventListener('click', async () => {
    const visible = panels.find(panel => !panel.hidden);
    try {
      await navigator.clipboard.writeText(visible.textContent);
      copy.textContent = 'Copied';
      status.textContent = 'Code example copied.';
      setTimeout(() => { copy.textContent = 'Copy'; }, 1800);
    } catch {
      const selection = window.getSelection();
      const range = document.createRange();
      range.selectNodeContents(visible);
      selection.removeAllRanges();
      selection.addRange(range);
      status.textContent = 'Code selected. Use your keyboard copy shortcut.';
    }
  });
  const downloads = [...document.querySelectorAll('[data-release-asset]')];
  const releaseBase = 'https://github.com/bkrabach/amplifier-smart-tool-reach/releases/download/';
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 8000);
  fetch('https://api.github.com/repos/bkrabach/amplifier-smart-tool-reach/releases/latest', {
    headers: { Accept: 'application/vnd.github+json' },
    credentials: 'omit',
    signal: controller.signal,
  }).then(response => {
    if (!response.ok) throw new Error('Release metadata unavailable');
    return response.json();
  }).then(release => {
    if (release.draft || release.prerelease || !Array.isArray(release.assets)) return;
    downloads.forEach(link => {
      const asset = release.assets.find(candidate => candidate.name === link.dataset.releaseAsset);
      if (!asset || typeof asset.browser_download_url !== 'string') return;
      const url = new URL(asset.browser_download_url);
      if (!url.href.startsWith(releaseBase) || url.search || url.hash) return;
      const path = url.pathname.split('/');
      if (path.length !== 7 || decodeURIComponent(path[6]) !== link.dataset.releaseAsset) return;
      link.href = url.href;
      link.dataset.downloadAvailable = 'true';
    });
  }).catch(() => {
    // The static release-page links remain usable without metadata or JavaScript.
  }).finally(() => clearTimeout(timeout));
})();
