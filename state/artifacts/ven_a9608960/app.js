document.addEventListener('DOMContentLoaded', () => {
  const sourceText = document.getElementById('sourceText');
  const templateSelect = document.getElementById('templateSelect');
  const previewArea = document.getElementById('previewArea');
  const copyBtn = document.getElementById('copyBtn');
  const downloadBtn = document.createElement('button');
  downloadBtn.textContent = 'Download .md';
  downloadBtn.id = 'downloadBtn';
  document.querySelector('.actions-section').appendChild(downloadBtn);

  const templates = {
    'Basic': 'Act as an expert assistant. Context: {{source}}. Task: {{task}}.',
    'Summary': 'Summarize the following text in 3 bullet points: {{source}}',
    'Code Review': 'Review this code for bugs and security risks: {{source}}',
    'Brainstorm': 'Give me 5 creative ideas based on: {{source}}',
    'Rewrite': 'Rewrite the following in a {{tone}} tone: {{source}}',
    'Q&A': 'Generate 3 challenging questions based on: {{source}}',
    'Explain Like I am 5': 'Explain this content to a 5-year-old: {{source}}',
    'Translate': 'Translate the following into {{language}}: {{source}}'
  };

  function updatePreview() {
    const selected = templateSelect.value;
    let result = templates[selected] || '';
    result = result.replace(/{{source}}/g, sourceText.value || '[No Source]');
    result = result.replace(/{{[a-z]+}}/g, '[Variable]');
    previewArea.textContent = result;
  }

  // Robust copy to clipboard with fallback for environments lacking clipboard permissions
  function copyToClipboard(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(text).catch(() => fallbackCopy(text));
    } else {
      return fallbackCopy(text);
    }
  }

  function fallbackCopy(text) {
    const textarea = document.createElement('textarea');
    textarea.value = text;
    // Position off-screen
    textarea.style.position = 'fixed';
    textarea.style.left = '-9999px';
    document.body.appendChild(textarea);
    textarea.select();
    try {
      document.execCommand('copy');
    } finally {
      document.body.removeChild(textarea);
    }
    return Promise.resolve();
  }

  templateSelect.addEventListener('change', updatePreview);
  sourceText.addEventListener('input', updatePreview);
  copyBtn.addEventListener('click', () => {
    copyToClipboard(previewArea.textContent)
      .then(() => alert('Copied!'))
      .catch(() => alert('Copy failed.'));
  });
  downloadBtn.addEventListener('click', () => {
    const blob = new Blob([previewArea.textContent], { type: 'text/markdown' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'prompt.md';
    a.click();
    URL.revokeObjectURL(url);
  });
  Object.keys(templates).forEach(t => {
    const opt = document.createElement('option');
    opt.value = t;
    opt.textContent = t;
    templateSelect.appendChild(opt);
  });
  updatePreview();
});