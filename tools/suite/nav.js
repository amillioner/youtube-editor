// Top bar shared by the three tools: which ones are running, quick switching, and the setup check.
(() => {
  const host = document.createElement('div');
  const body = getComputedStyle(document.body);
  host.style.cssText = `flex:none;margin:-${body.paddingTop} -${body.paddingRight} ${body.paddingTop} -${body.paddingLeft}`;
  // A shadow root, so the bar looks the same whatever the page's own styles are.
  const root = host.attachShadow({ mode: 'open' });
  root.innerHTML = `
    <style>
      :host { all: initial; display: block; font: 13px/1.4 "Segoe UI", system-ui, sans-serif; color: #dfe5ea; }
      nav { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; padding: 6px 16px; background: #0a0d0f; border-bottom: 1px solid #ffffff1f; }
      a, button { font: inherit; color: #a3adb5; background: none; border: 0; border-radius: 6px; padding: 5px 10px; text-decoration: none; cursor: pointer; }
      a:hover, button:hover { background: #ffffff14; color: #fff; }
      a:focus-visible, button:focus-visible { outline: 2px solid #7fb4ff; outline-offset: 1px; }
      a[aria-current] { color: #fff; background: #ffffff1f; }
      a[aria-disabled] { cursor: default; opacity: .7; }
      .dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; background: #6b757d; margin-right: 6px; }
      .on { background: #4caf82; } .warn { background: #d9a441; } .bad { background: #e06c6c; }
      .grow { flex: 1; }
      #panel { padding: 10px 16px 12px; background: #11161a; border-bottom: 1px solid #ffffff1f; }
      ul { list-style: none; margin: 0 0 8px; padding: 0; display: grid; gap: 4px 24px; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); }
      li span:last-child { color: #a3adb5; }
      [hidden] { display: none; }
    </style>
    <nav aria-label="Tools"><span id="tools"></span><span class="grow"></span>
      <button id="setup" aria-expanded="false" aria-controls="panel">Checking setup…</button></nav>
    <div id="panel" hidden><ul></ul><button id="again">Check again</button></div>`;
  document.body.prepend(host);
  const $ = (s) => root.querySelector(s);

  async function get(url) {
    const res = await fetch(url);
    if (!res.ok) throw new Error(res.status);
    return res.json();
  }

  function showTools(state) {
    $('#tools').replaceChildren(...state.tools.map((t) => {
      const a = document.createElement('a');
      const dot = document.createElement('span');
      dot.className = `dot ${t.running ? 'on' : ''}`;
      a.append(dot, t.name);
      if (t.id === state.self) {
        a.setAttribute('aria-current', 'page');
        a.title = state.lost ? 'Stopped' : 'Running';
      } else if (t.running) {
        // Its own tab, so switching never loses what is half filled in here.
        a.href = `${location.protocol}//${location.hostname}:${t.port}/`;
        a.target = `yt-tools-${t.id}`;
        a.title = 'Running. Opens in its own tab';
      } else {
        a.setAttribute('aria-disabled', 'true');
        a.title = 'Not running. Double-click start.bat to start it';
      }
      return a;
    }));
  }

  let last = null;
  async function refreshTools() {
    try {
      last = await get('/api/suite');
    } catch (_) {
      if (!last) return;
      last = { ...last, lost: true, tools: last.tools.map((t) => (t.id === last.self ? { ...t, running: false } : t)) };
    }
    showTools(last);
  }

  async function refreshSetup(fresh) {
    try {
      const { checks } = await get(`/api/health${fresh ? '?fresh=1' : ''}`);
      const broken = checks.filter((c) => c.required && !c.ok).length;
      const off = checks.filter((c) => !c.required && !c.ok).length;
      const dot = document.createElement('span');
      dot.className = `dot ${broken ? 'bad' : off ? 'warn' : 'on'}`;
      $('#setup').replaceChildren(dot, broken ? 'Setup: ffmpeg is missing' : off ? `Setup: ${off} optional off` : 'Setup: all on');
      $('#panel ul').replaceChildren(...checks.map((c) => {
        const li = document.createElement('li');
        const d = document.createElement('span');
        d.className = `dot ${c.ok ? 'on' : c.required ? 'bad' : 'warn'}`;
        const name = document.createElement('b');
        name.textContent = `${c.name} ${c.ok ? '' : c.required ? '(missing) ' : '(off) '}`;
        const msg = document.createElement('span');
        msg.textContent = c.message;
        li.append(d, name, msg);
        return li;
      }));
    } catch (_) {
      $('#setup').textContent = 'Setup: could not check';
    }
  }

  $('#setup').onclick = () => {
    $('#panel').hidden = !$('#panel').hidden;
    $('#setup').setAttribute('aria-expanded', String(!$('#panel').hidden));
  };
  $('#again').onclick = async (e) => {
    e.target.disabled = true;
    await refreshSetup(true);
    e.target.disabled = false;
  };
  refreshTools();
  refreshSetup(false);
  setInterval(() => { if (!document.hidden) refreshTools(); }, 15000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refreshTools(); });
})();
