document.addEventListener('DOMContentLoaded', () => {
  const sourceText = document.getElementById('sourceText');
  const templateSelect = document.getElementById('templateSelect');
  const variableInputs = document.getElementById('variableInputs');
  const previewArea = document.getElementById('previewArea');
  const downloadFormat = document.getElementById('downloadFormat');

  const defaultTemplates = {
    'Basic': 'Act as an expert assistant. Context: {{source}}. Task: {{task}}.',
    'Summary': 'Summarize the following text in 3 bullet points: {{source}}'
  };

  let savedTemplates = JSON.parse(localStorage.getItem('forge_templates')) || defaultTemplates;

  function renderTemplates() {
    templateSelect.innerHTML = '';
    Object.keys(savedTemplates).forEach(t => {
      const opt = document.createElement('option');
      opt.value = t; opt.textContent = t; templateSelect.appendChild(opt);
    });
  }

  function updatePreview() {
    const template = savedTemplates[templateSelect.value] || '';
    const variables = [...template.matchAll(/{{([^}]+)}}/g)].map(m => m[1]).filter(v => v !== 'source');
    
    variableInputs.innerHTML = '';
    variables.forEach(v => {
      const div = document.createElement('div');
      div.innerHTML = `<label>${v}</label><input type="text" class="var-input" data-var="{{${v}}}">`;
      variableInputs.appendChild(div);
      div.querySelector('input').addEventListener('input', updatePreview);
    });

    let result = template.replace(/{{source}}/g, sourceText.value || '[Source]');
    document.querySelectorAll('.var-input').forEach(input => {
      result = result.replace(input.dataset.var, input.value || '[Value]');
    });
    previewArea.textContent = result;
  }

  templateSelect.addEventListener('change', updatePreview);
  sourceText.addEventListener('input', updatePreview);
  document.getElementById('downloadBtn').addEventListener('click', () => {
    const format = downloadFormat.value;
    const blob = new Blob([previewArea.textContent], { type: format === 'json' ? 'application/json' : 'text/plain' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `prompt.${format === 'json' ? 'json' : 'md'}`;
    a.click();
  });

  renderTemplates();
  updatePreview();
});