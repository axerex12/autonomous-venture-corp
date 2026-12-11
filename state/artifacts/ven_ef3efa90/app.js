const STORAGE_KEY = 'ai_bookmarks_data';
const QUOTA_KEY = 'ai_quota_usage';
const MAX_QUOTA = 20;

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

function incrementQuota() {
    const usage = getQuotaUsage() + 1;
    localStorage.setItem(QUOTA_KEY, JSON.stringify(usage));
    updateQuotaDisplay();
}

function updateQuotaDisplay() {
    const usage = getQuotaUsage();
    document.getElementById('quota-display').innerText = `Quota: ${usage}/${MAX_QUOTA}`;
}

async function summarizeBookmark() {
    const url = document.getElementById('bookmark-url').value.trim();
    const banner = document.getElementById('status-banner');
    if (!url) {
        alert('Enter a URL');
        return;
    }
    // Simulate processing latency without performing a network request.
    const start = performance.now();
    // Simple placeholder summary generation.
    const summary = `Auto-generated summary for ${url}`;
    const latency = (performance.now() - start).toFixed(2) + 'ms';
    const newEntry = { url, summary, date: Date.now(), latency };
    const data = getStored();
    data.push(newEntry);
    saveStored(data);
    renderList();
    incrementQuota();
    // Hide any previous error banner.
    banner.classList.add('hidden');
}

function renderList() {
    const list = document.getElementById('bookmark-list');
    list.innerHTML = '';
    getStored().forEach(b => {
        const div = document.createElement('div');
        div.className = 'bookmark-card';
        div.innerHTML = `<h3>${b.url}</h3><p>${b.summary}</p><small>Latency: ${b.latency}</small>`;
        list.appendChild(div);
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
updateQuotaDisplay();
renderList();