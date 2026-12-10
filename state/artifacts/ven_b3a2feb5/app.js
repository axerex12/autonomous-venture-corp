const render = (items) => {
  const container = document.getElementById('registry-grid');
  if (!container) return; // guard against missing container
  // Build cards with data attributes – no inline event handlers
  container.innerHTML = items.map(s => {
    // Escape single quotes for the data-config attribute
    const safeConfig = s.config.replace(/'/g, "&#39;");
    return `<div class='card' data-server-id='${s.id}'>
        <h3>${s.name}</h3>
        <p>Domain: ${s.domain}</p>
        <span class='status'>${s.status.toUpperCase()}</span>
        <button class='copy-btn' data-config='${safeConfig}'>Copy JSON Config</button>
      </div>`;
  }).join('');

  // Perform verification for each rendered server and update status badge safely
  items.forEach(s => {
    APIProxy.verifyServer(s.id)
      .then(res => {
        const statusEl = container.querySelector(`[data-server-id='${s.id}'] .status`);
        if (!statusEl) return; // element may have been removed by a subsequent render
        if (res && res.active) {
          statusEl.textContent = 'VERIFIED';
          statusEl.style.background = '#064e3b';
        } else {
          statusEl.textContent = 'UNVERIFIED';
          statusEl.style.background = '#9b2c2c';
        }
      })
      .catch(() => {
        const statusEl = container.querySelector(`[data-server-id='${s.id}'] .status`);
        if (!statusEl) return;
        statusEl.textContent = 'ERROR';
        statusEl.style.background = '#9b2c2c';
      });
  });
};

const copyConfig = (cfg) => {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(cfg).catch(() => {});
    alert('Config copied!');
  } else {
    // Fallback for browsers without Clipboard API
    const textarea = document.createElement('textarea');
    textarea.value = cfg;
    document.body.appendChild(textarea);
    textarea.select();
    document.execCommand('copy');
    document.body.removeChild(textarea);
    alert('Config copied!');
  }
};

// Delegated click handling for copy buttons
const registryGrid = document.getElementById('registry-grid');
if (registryGrid) {
  registryGrid.addEventListener('click', (e) => {
    const btn = e.target.closest('.copy-btn');
    if (btn) {
      const cfg = btn.dataset.config;
      copyConfig(cfg);
    }
  });
}

const searchInput = document.getElementById('search');
const domainSelect = document.getElementById('domain-filter');
if (searchInput) searchInput.addEventListener('input', update);
if (domainSelect) domainSelect.addEventListener('change', update);

function update() {
  const searchVal = (searchInput?.value || '').toLowerCase();
  const domainVal = domainSelect?.value || 'all';
  const filtered = mcpServers.filter(s =>
    (domainVal === 'all' || s.domain === domainVal) &&
    s.name.toLowerCase().includes(searchVal)
  );
  render(filtered);
}

render(mcpServers);

// Populate domain filter dropdown
if (domainSelect) {
  const domains = [...new Set(mcpServers.map(s => s.domain))];
  domains.forEach(d => {
    const opt = document.createElement('option');
    opt.value = d;
    opt.textContent = d;
    domainSelect.appendChild(opt);
  });
}