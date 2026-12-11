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
    return JSON.parse(localStorage.getItem(QUOTA_KEY) || '0');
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
    const display = document.getElementById('quota-display');
    if (display) {
        display.innerText = `Quota: ${usage}/${MAX_QUOTA}`;
    }
}

function incrementQuota() {
    const usage = getQuotaUsage() + 1;
    localStorage.setItem(QUOTA_KEY, JSON.stringify(usage));
    updateQuotaDisplay();
}

// API key handling
function setApiKey(key) {
    chrome.storage.local.set({ apiKey: key });
}

function getApiKey() {
    return new Promise((resolve, reject) => {
        chrome.storage.local.get(['apiKey'], (result) => {
            if (chrome.runtime.lastError) {
                reject(chrome.runtime.lastError);
            } else {
                resolve(result.apiKey || null);
            }
        });
    });
}

// Summarization helpers
async function fetchPageContent(url) {
    const response = await fetch(url);
    if (!response.ok) {
        throw new Error('Failed to fetch page: ' + response.status);
    }
    const text = await response.text();
    const sentences = text.match(/[^.!?]+[.!?]+/g);
    if (sentences && sentences.length > 0) {
        return sentences.slice(0, 2).join(' ') + '.';
    }
    return 'Auto-generated summary for ' + url;
}

function generateSummary(text, url) {
    const sentences = text.match(/[^.!?]+[.!?]+/g);
    if (sentences && sentences.length > 0) {
        return sentences.slice(0, 2).join(' ') + '.';
    }
    return 'Auto-generated summary for ' + url;
}

// Main summarize function
async function summarizeBookmark() {
    const urlInput = document.getElementById('bookmark-url');
    const banner = document.getElementById('status-banner');
    if (!urlInput) return;
    const url = urlInput.value.trim();
    if (!url) {
        banner.textContent = 'Please enter a URL.';
        banner.classList.remove('hidden');
        setTimeout(() => banner.classList.add('hidden'), 3000);
        return;
    }
    banner.classList.remove('hidden');
    banner.textContent = 'Summarizing...';
    try {
        const content = await fetchPageContent(url);
        const summary = generateSummary(content, url);
        const newEntry = { url, summary, date: Date.now(), latency: '', tags: [] };
        const data = getStored();
        data.push(newEntry);
        saveStored(data);
        renderList();
        incrementQuota();
        banner.textContent = 'Summarized successfully!';
    } catch (e) {
        console.error(e);
        banner.textContent = 'Error summarizing.';
    } finally {
        setTimeout(() => banner.classList.add('hidden'), 2000);
    }
}

// Export bookmarks as JSON file
function exportBookmarks() {
    const data = getStored();
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'bookmarks_export.json';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
}

// Sync function
async function syncBookmarks() {
    const apiKey = await getApiKey();
    if (!apiKey) {
        const banner = document.getElementById('status-banner');
        banner.textContent = 'Please enter an API key.';
        banner.classList.remove('hidden');
        setTimeout(() => banner.classList.add('hidden'), 3000);
        return;
    }
    const data = getStored();
    const endpoint = 'https://api.notion.com/v1/bookmarks';
    try {
        const response = await fetch(endpoint, {
            method: 'POST',
            headers: {
                'Authorization': `Bearer ${apiKey}`,
                'Content-Type': 'application/json'
            },
            body: JSON.stringify(data)
        });
        const banner = document.getElementById('status-banner');
        if (response.ok) {
            banner.textContent = 'Synced successfully.';
        } else {
            const err = await response.text();
            banner.textContent = 'Sync failed: ' + err;
        }
        banner.classList.remove('hidden');
        setTimeout(() => banner.classList.add('hidden'), 3000);
    } catch (err) {
        console.error('Sync error:', err);
        const banner = document.getElementById('status-banner');
        banner.textContent = 'Sync error: ' + err.message;
        banner.classList.remove('hidden');
        setTimeout(() => banner.classList.add('hidden'), 3000);
    }
}

// Render list with optional filter
function renderList(filter = '') {
    const list = document.getElementById('bookmark-list');
    if (!list) return;
    list.innerHTML = '';
    getStored().forEach(b => {
        const matches = b.url.toLowerCase().includes(filter) ||
            b.summary.toLowerCase().includes(filter) ||
            (b.tags || []).some(t => t.toLowerCase().includes(filter));
        if (!filter || matches) {
            const div = document.createElement('div');
            div.className = 'bookmark-card';
            const tags = (b.tags || []).join(' ');
            div.innerHTML = `<h3><a href="${b.url}" target="_blank">${b.url}</a></h3>` +
                `<p>${b.summary}</p>` +
                `<small>Latency: ${b.latency}</small>` +
                `<div>${tags}</div>`;
            list.appendChild(div);
        }
    });
}

// Event listeners (ensure elements exist before attaching)
const btnSummarize = document.getElementById('btn-summarize');
if (btnSummarize) btnSummarize.addEventListener('click', summarizeBookmark);
const btnExport = document.getElementById('btn-export');
if (btnExport) btnExport.addEventListener('click', exportBookmarks);
const btnSync = document.getElementById('btn-sync');
if (btnSync) btnSync.addEventListener('click', syncBookmarks);

const searchInput = document.getElementById('search-input');
if (searchInput) {
    searchInput.addEventListener('input', (e) => {
        const term = e.target.value.trim().toLowerCase();
        renderList(term);
    });
}

const apiKeyInput = document.getElementById('api-key');
if (apiKeyInput) {
    apiKeyInput.addEventListener('input', (e) => {
        setApiKey(e.target.value);
    });
}

// Initialization
updateQuotaDisplay();
renderList();