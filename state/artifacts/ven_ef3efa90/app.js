const STORAGE_KEY = 'ai_bookmarks_data';
const QUOTA_KEY = 'ai_quota_usage';
const MAX_QUOTA = 20;
const LAST_RESET_KEY = 'ai_quota_last_reset';

function getStored() {
    return JSON.parse(localStorage.getItem(STORAGE_KEY) || '[]');
}

function saveStored(data) {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(data));
    updateQuotaDisplay();
}

function getQuotaUsage() {
    const stored = JSON.parse(localStorage.getItem(QUOTA_KEY) || '0');
    return stored;
}

function getLastResetTimestamp() {
    return JSON.parse(localStorage.getItem(LAST_RESET_KEY) || '0');
}

function resetQuotaIfNewDay() {
    const now = Date.now();
    const last = getLastResetTimestamp();
    const oneDay = 24 * 60 * 60 * 1000;
    if (now - last > oneDay) {
        localStorage.setItem(QUOTA_KEY, JSON.stringify(0));
        localStorage.setItem(LAST_RESET_KEY, JSON.stringify(now));
    }
}

function updateQuotaDisplay() {
    resetQuotaIfNewDay();
    const usage = getQuotaUsage();
    document.getElementById('quota-display').innerText = `Quota: ${usage}/${MAX_QUOTA}`;
}

function incrementQuota() {
    const usage = getQuotaUsage() + 1;
    localStorage.setItem(QUOTA_KEY, JSON.stringify(usage));
    updateQuotaDisplay();
}

async function summarizeBookmark() {
    const url = document.getElementById('bookmark-url').value.trim();
    const banner = document.getElementById('status-banner');
    if (!url) {
        alert('Enter a URL');
        return;
    }
    const start = performance.now();
    const summary = `Auto-generated summary for ${url}`;
    const latency = (performance.now() - start).toFixed(2) + 'ms';
    const newEntry = { url, summary, date: Date.now(), latency };
    const data = getStored();
    data.push(newEntry);
    saveStored(data);
    renderList();
    incrementQuota();
    banner.classList.add('hidden');
}

function renderList(filter = '') {
    const list = document.getElementById('bookmark-list');
    list.innerHTML = '';
    getStored().forEach(b => {
        const matches = b.url.toLowerCase().includes(filter) ||
                      b.summary.toLowerCase().includes(filter) ||
                      (b.tags || []).some(t => t.toLowerCase().includes(filter));
        if (!filter || matches) {
            const div = document.createElement('div');
            div.className = 'bookmark-card';
            div.innerHTML = '<h3>' + b.url + '</h3><p>' + b.summary + '</p><small>Latency: ' + b.latency + '</small> ' + (b.tags || []).join(' ');
            list.appendChild(div);
        }
    });
}

function exportBookmarks() {
    const data = getStored();
    const jsonStr = JSON.stringify(data, null, 2);
    const blob = new Blob([jsonStr], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'bookmarks_export.json';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
}

document.getElementById('btn-summarize').addEventListener('click', summarizeBookmark);
document.getElementById('btn-export').addEventListener('click', exportBookmarks);
const searchInput = document.getElementById('search-input');
if (searchInput) {
    searchInput.addEventListener('input', (e) => renderList(e.target.value.trim().toLowerCase()));
}
updateQuotaDisplay();
renderList();