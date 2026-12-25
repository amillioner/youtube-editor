// "Pick from a folder": the server reads the video in place, so nothing is uploaded.
function fmtSize(bytes) {
  return bytes >= 1024 ** 3 ? `${(bytes / 1024 ** 3).toFixed(2)} GB` : `${(bytes / 1024 ** 2).toFixed(1)} MB`;
}

// box: an empty <details>. onPick gets { name, path, size }.
function folderPicker(box, storageKey, onPick) {
  box.className = 'folder';
  box.innerHTML = `
    <style>
      .folder { margin-top: 10px; font-size: 13px; }
      .folder summary { cursor: pointer; color: var(--accent); }
      .folder .folder-bar { display: flex; gap: 6px; margin: 8px 0; }
      .folder input { width: 100%; min-width: 0; }
      .folder .folder-bar input { flex: 1; }
      .folder-list { max-height: 260px; overflow-y: auto; border: 1px solid #ffffff1f; border-radius: 6px; margin-top: 8px; }
      .folder-list button {
        display: flex; justify-content: space-between; gap: 12px; width: 100%; padding: 7px 10px; text-align: left;
        background: none; border: 0; border-radius: 0; border-bottom: 1px solid #ffffff14; color: var(--text);
        font: inherit; font-size: 12px; cursor: pointer;
      }
      .folder-list button:hover, .folder-list button:focus-visible { background: #ffffff14; }
      .folder-list button span:last-child { color: var(--dim); white-space: nowrap; }
    </style>
    <summary>Pick from a folder (no upload, best for large files)</summary>
    <div class="folder-bar">
      <button type="button" class="mini" data-up title="Parent folder">↑ Up</button>
      <input type="text" data-path aria-label="Folder path" spellcheck="false">
      <button type="button" class="mini" data-go>Open</button>
    </div>
    <input type="text" data-filter placeholder="Filter by name" aria-label="Filter videos by name">
    <div class="folder-list"></div>`;
  const $ = (s) => box.querySelector(s);
  const list = $('.folder-list');
  let folder = null;

  async function open(path) {
    list.textContent = 'Loading…';
    try {
      const res = await fetch(`/api/folder?path=${encodeURIComponent(path)}`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.error);
      folder = data;
      $('[data-path]').value = data.path;
      $('[data-filter]').value = '';
      $('[data-up]').disabled = !data.parent;
      localStorage.setItem(storageKey, data.path);
      render();
    } catch (e) {
      list.textContent = e.message;
    }
  }

  function render() {
    const want = $('[data-filter]').value.trim().toLowerCase();
    const row = (left, right, onClick) => {
      const b = document.createElement('button');
      b.type = 'button';
      [left, right].forEach((t) => { const el = document.createElement('span'); el.textContent = t; b.appendChild(el); });
      b.onclick = onClick;
      return b;
    };
    const match = (x) => x.name.toLowerCase().includes(want);
    list.replaceChildren(
      ...folder.dirs.filter(match).map((d) => row(`📁 ${d.name}`, '', () => open(d.path))),
      ...folder.files.filter(match).map((f) => row(f.name, `${fmtSize(f.size)} · ${new Date(f.modified * 1000).toLocaleDateString()}`, () => {
        box.open = false;
        onPick(f);
      })),
    );
    if (!list.children.length) list.textContent = 'No videos here.';
  }

  const onEnter = (el, run) => el.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); run(); }
  });
  box.addEventListener('toggle', async () => {
    if (!box.open || folder) return;
    await open(localStorage.getItem(storageKey) || '');
    if (!folder) open(''); // the remembered folder is gone
  });
  $('[data-filter]').addEventListener('input', () => { if (folder) render(); });
  $('[data-up]').onclick = () => { if (folder && folder.parent) open(folder.parent); };
  $('[data-go]').onclick = () => open($('[data-path]').value);
  onEnter($('[data-path]'), () => open($('[data-path]').value));
  onEnter($('[data-filter]'), () => {});
}
