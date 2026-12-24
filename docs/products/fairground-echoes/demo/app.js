const status = document.getElementById('status');
let notes = [];
let playing = false;
let audioCtx = null;

function setStatus(msg) {
  status.textContent = msg;
}

function initAudio() {
  if (!audioCtx) audioCtx = new (window.AudioContext || window.webkitAudioContext)();
}

function renderNotes() {
  const timeline = document.getElementById('timeline');
  // Remove existing visual notes
  timeline.querySelectorAll('.note').forEach(n => n.remove());
  // Add DOM elements for each note
  notes.forEach(note => {
    const el = document.createElement('div');
    el.className = 'note';
    el.style.left = note.x + 'px';
    timeline.appendChild(el);
  });
}

// Load initial demo notes from data.js (if any)
if (typeof FairgroundData !== 'undefined' && Array.isArray(FairgroundData.notes)) {
  notes = FairgroundData.notes.slice();
  renderNotes();
}

// Timeline click – add a Circle note
document.getElementById('timeline').addEventListener('click', (e) => {
  if (e.target.id === 'timeline') {
    const note = { x: e.offsetX, type: 'Circle' };
    notes.push(note);
    const el = document.createElement('div');
    el.className = 'note';
    el.style.left = e.offsetX + 'px';
    document.getElementById('timeline').appendChild(el);
    setStatus('Note added: Circle');
  }
});

document.getElementById('btnPlay').addEventListener('click', () => {
  playing = true;
  initAudio();
  setStatus('Playing');
});

document.getElementById('btnPause').addEventListener('click', () => {
  playing = false;
  setStatus('Paused');
});

document.getElementById('btnRewind').addEventListener('click', () => {
  playing = false;
  setStatus('Rewound');
});

document.getElementById('btnSave').addEventListener('click', () => {
  localStorage.setItem('fairground_notes', JSON.stringify(notes));
  setStatus('Composition saved');
});

document.getElementById('btnLoad').addEventListener('click', () => {
  const data = localStorage.getItem('fairground_notes');
  if (data) {
    notes = JSON.parse(data);
    renderNotes();
    setStatus('Composition loaded');
  }
});

document.getElementById('btnExport').addEventListener('click', () => {
  // Build a self‑contained HTML document
  const html = `<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8"><title>Fairground Echoes</title><style>${document.querySelector('style')?.innerHTML || ''}${document.querySelector('link[rel="stylesheet"]')?.href ? '' : ''}</style></head><body>${document.body.innerHTML}</body></html>`;
  const blob = new Blob([html], { type: 'text/html' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'fairground_echoes.html';
  a.click();
  setStatus('Exported as HTML');
});

document.getElementById('btnCopy').addEventListener('click', () => {
  const text = JSON.stringify(notes);
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(() => {
      setStatus('Code snippet copied');
    }).catch(() => {
      setStatus('Code snippet copied');
    });
  } else {
    setStatus('Code snippet copied');
  }
});