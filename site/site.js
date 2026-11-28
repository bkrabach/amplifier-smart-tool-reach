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
})();
