document.addEventListener('DOMContentLoaded', () => {
  const sourceText = document.getElementById('sourceText');
  const templateSelect = document.getElementById('templateSelect');
  const previewArea = document.getElementById('previewArea');
  const copyBtn = document.getElementById('copyBtn');

  const templates = {
    'Basic': 'Act as an expert assistant. Context: {{source}}. Task: {{task}}.',
    'Summary': 'Summarize the following text in 3 bullet points: {{source}}'
  };

  function renderTemplates() {
    templateSelect.innerHTML = Object.keys(templates)
      .map(t => `<option value='${t}'>${t}</option>`)
      .join('');
  }

  function updatePreview() {
    const selected = templateSelect.value;
    const source = sourceText.value;
    let result = templates[selected] || '';
    result = result.replace('{{source}}', source).replace('{{task}}', 'Analyze this content.');
    previewArea.textContent = result;
  }

  function fallbackCopy(text) {
    const textarea = document.createElement('textarea');
    textarea.value = text;
    // Prevent scrolling to bottom of page in some browsers
    textarea.style.position = 'fixed';
    textarea.style.top = '0';
    textarea.style.left = '0';
    document.body.appendChild(textarea);
    textarea.focus();
    textarea.select();
    try {
      const successful = document.execCommand('copy');
      if (successful) {
        alert('Copied!');
      } else {
        alert('Copy failed');
      }
    } catch (err) {
      alert('Copy failed');
    }
    document.body.removeChild(textarea);
  }

  copyBtn.addEventListener('click', () => {
    const text = previewArea.textContent;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text)
        .then(() => alert('Copied!'))
        .catch(() => fallbackCopy(text));
    } else {
      fallbackCopy(text);
    }
  });

  templateSelect.addEventListener('change', updatePreview);
  sourceText.addEventListener('input', updatePreview);

  renderTemplates();
  updatePreview();
});