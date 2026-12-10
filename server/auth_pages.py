"""Standalone HTML pages for unauthenticated login and email-invite registration.

Kept separate from `server/main.py` and hashed dynamically by `_inline_hashes()`
so strict Content-Security-Policy holds for every auth surface.
"""

from __future__ import annotations

_SHARED_HEAD = """<!doctype html><html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>{title}</title>
<script>
  try {{
    var theme = localStorage.getItem('nexttex.theme');
    if (theme === 'light' || theme === 'dark') document.documentElement.dataset.theme = theme;
  }} catch (e) {{}}
</script>
<style>
  :root {{
    color-scheme: light dark;
    --surround:light-dark(#EAF0F6, #161D26);
    --surface:light-dark(#FDFEFF, #202933);
    --surface-3:light-dark(#E2E9F1, #344253);
    --ink:light-dark(#172334, #E6EBF2);
    --ink-2:light-dark(#3F5065, #C7D1DD);
    --ink-3:light-dark(#536477, #A7B7C8);
    --control-line:light-dark(#758598, #75869A);
    --pen:light-dark(#1858A8, #84B7FF);
    --on-pen:light-dark(#FFFFFF, #101E32);
    --error:light-dark(#AB3439, #FF958F);
  }}
  :root[data-theme="dark"] {{ color-scheme: dark; }}
  :root[data-theme="light"] {{ color-scheme: light; }}
  * {{ box-sizing: border-box; }}
  ::selection {{ background: color-mix(in oklab, var(--pen) 22%, transparent); }}
  body {{ margin:0; min-height:100dvh; display:grid; place-items:center;
          grid-template-columns:minmax(0,1fr);
          background:var(--surround); color:var(--ink);
          font:13.5px/1.55 ui-sans-serif,system-ui,sans-serif; padding:1.5rem; }}
  main {{ background:var(--surface); border:1px solid var(--surface-3);
          border-radius:8px; padding:18px; width:min(24rem,100%); min-width:0;
          box-shadow:0 3px 12px rgb(20 33 52 / 10%); }}
  .top {{ display:flex; align-items:center; gap:8px; }}
  h1 {{ font:600 15px/1.3 ui-sans-serif,system-ui,sans-serif; margin:0; }}
  .lead {{ color:var(--ink-3); margin:6px 0 14px; font-size:12.5px; }}
  .row {{ margin-top:10px; }}
  label {{ display:block; font-size:12.5px; color:var(--ink-3); margin-bottom:4px; }}
  input {{ width:100%; padding:6px 8px; font:inherit; color:var(--ink);
           background:var(--surface); border:1px solid var(--control-line);
           border-radius:4px; }}
  input[readonly] {{ background:var(--surround); color:var(--ink-2); }}
  input:focus-visible, button:focus-visible {{
    outline:2px solid var(--pen); outline-offset:2px; }}
  button {{ margin-top:14px; width:100%; height:30px; font:inherit;
            font-weight:600; color:var(--on-pen); background:var(--pen);
            border:0; border-radius:4px; cursor:pointer; }}
  button:hover:not([disabled]) {{ background:color-mix(in oklab, var(--pen) 90%, var(--ink)); }}
  button[disabled] {{ background:var(--surface-3); color:var(--ink-3); cursor:default; }}
  code {{ font:12px ui-monospace,SFMono-Regular,monospace; }}
  pre {{ margin:4px 0 0; padding:5px 8px; background:var(--surround);
         border:1px solid var(--surface-3); border-radius:3px;
         overflow-x:auto; color:var(--ink-2); }}
  p {{ margin:10px 0 0; }}
  .aside {{ color:var(--ink-3); font-size:12.5px; }}
  #e {{ color:var(--error); font-size:12.5px; margin:8px 0 0; }}
  .logo-pen-hi {{ fill:color-mix(in oklab, var(--pen) 74%, white); }}
  .logo-pen-mid {{ fill:var(--pen); }}
  .logo-pen-lo {{ fill:color-mix(in oklab, var(--pen) 82%, black); }}
  .logo-pen-lip {{ fill:color-mix(in oklab, var(--pen) 54%, black); }}
  .logo-hint-hi {{ fill:#1FA28A; }}
  .logo-hint-lo {{ fill:#007161; }}
  .logo-hint-lip {{ fill:#00463C; }}
  .logo-spark {{ fill:#F2B63D; }}
  .logo-spark-lip {{ fill:#9A6208; }}
  .logo-slash-top {{ fill:#FFFFFF; }}
  .logo-slash-side {{ fill:color-mix(in oklab, var(--pen) 24%, white); }}
</style>
<main>
  <div class=top>
    <svg width="24" height="24" viewBox="0 0 48 48" role="img" aria-label="{brand}">
      <polygon points="9.5,9.5 24,14.5 38.5,9.5 33.5,24 38.5,38.5 24,33.5 9.5,38.5 14.5,24" class="logo-hint-lip" transform="translate(1.2,2.8)" />
      <polygon points="9.5,9.5 24,14.5 38.5,9.5 33.5,24 38.5,38.5 24,33.5 9.5,38.5 14.5,24" class="logo-hint-lo" />
      <polygon points="9.5,9.5 24,14.5 24,24 14.5,24" class="logo-hint-hi" />
      <polygon points="38.5,9.5 24,14.5 24,24" class="logo-hint-hi" />
      <polygon points="24,2.5 30.2,16.6 44.5,22.8 30.2,29 24,43.2 17.8,29 3.5,22.8 17.8,16.6" class="logo-pen-lip" transform="translate(1.2,3.0)" />
      <polygon points="24,2.5 24,22.8 17.8,16.6" class="logo-pen-hi" />
      <polygon points="3.5,22.8 24,22.8 17.8,16.6" class="logo-pen-hi" />
      <polygon points="24,2.5 30.2,16.6 24,22.8" class="logo-pen-mid" />
      <polygon points="30.2,16.6 44.5,22.8 24,22.8" class="logo-pen-mid" />
      <polygon points="3.5,22.8 24,22.8 17.8,29" class="logo-pen-mid" />
      <polygon points="17.8,29 24,22.8 24,43.2" class="logo-pen-mid" />
      <polygon points="44.5,22.8 30.2,29 24,22.8" class="logo-pen-lo" />
      <polygon points="30.2,29 24,43.2 24,22.8" class="logo-pen-lo" />
      <polygon points="41.5,5.5 45,9 41.5,12.5 38,9" class="logo-spark-lip" transform="translate(0.7,1.4)" />
      <polygon points="41.5,5.5 45,9 41.5,12.5 38,9" class="logo-spark" />
      <polygon points="6.8,34 9.5,36.8 6.8,39.6 4.1,36.8" class="logo-spark-lip" transform="translate(0.6,1.2)" />
      <polygon points="6.8,34 9.5,36.8 6.8,39.6 4.1,36.8" class="logo-spark" />
      <rect x="6.6" y="7.4" width="3.6" height="3.6" rx="0.8" class="logo-spark" transform="rotate(45 8.4 9.2)" />
      <polygon points="16.8,13.2 21.8,11.8 31.4,32.2 26.4,33.6" class="logo-pen-lip" transform="translate(1.2,2.2)" />
      <polygon points="16.8,13.2 21.8,11.8 31.4,32.2 26.4,33.6" class="logo-slash-side" />
      <polygon points="16.8,13.2 21.8,11.8 26.8,22.5 21.8,23.9" class="logo-slash-top" />
    </svg>
    <h1>{brand}</h1>
  </div>
"""

_LAB_SIGN_IN_SCRIPT = """
  var f = document.getElementById('f');
  if (f) f.addEventListener('submit', async function (ev) {
    ev.preventDefault();
    var e = document.getElementById('e'), b = f.querySelector('button');
    e.hidden = true; b.disabled = true; b.textContent = 'Signing in\\u2026';
    try {
      var r = await fetch('/api/login', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          email: document.getElementById('em').value.trim(),
          password: document.getElementById('p').value
        })
      });
      var d = await r.json().catch(function () { return {}; });
      if (r.ok) { location.reload(); return; }
      e.textContent = d.error || d.detail || 'Could not sign in.';
      e.hidden = false;
    } catch (err) {
      e.textContent = 'Could not reach the server.';
      e.hidden = false;
    }
    b.disabled = false; b.textContent = 'Sign in';
    var p = document.getElementById('p');
    if (p) p.select();
  });
"""

_REGISTER_SCRIPT = """
  var params = new URLSearchParams(location.search);
  var token = params.get('token') || '';
  var form = document.getElementById('reg');
  var status = document.getElementById('status');
  var err = document.getElementById('e');
  var emailEl = document.getElementById('em');
  var roleEl = document.getElementById('role-note');

  function showError(msg) {
    err.textContent = msg;
    err.hidden = false;
  }

  async function init() {
    if (!token) {
      status.textContent = 'Missing invitation token. Open the exact link sent by your administrator.';
      return;
    }
    try {
      var r = await fetch('/api/register/preview?token=' + encodeURIComponent(token));
      var d = await r.json().catch(function () { return {}; });
      if (!r.ok) {
        status.textContent = d.error || d.detail || 'This invitation link is no longer valid.';
        return;
      }
      emailEl.value = d.email || '';
      roleEl.textContent = 'Invited role: ' + (d.role || 'member');
      status.hidden = true;
      form.hidden = false;
      var nm = document.getElementById('nm');
      if (nm) nm.focus();
    } catch (ex) {
      status.textContent = 'Could not reach the server.';
    }
  }
  init();

  form.addEventListener('submit', async function (ev) {
    ev.preventDefault();
    err.hidden = true;
    var name = document.getElementById('nm').value.trim();
    var p1 = document.getElementById('p1').value;
    var p2 = document.getElementById('p2').value;
    if (p1 !== p2) { showError('The two passwords do not match.'); return; }
    var btn = form.querySelector('button');
    btn.disabled = true; btn.textContent = 'Creating account\\u2026';
    try {
      var r = await fetch('/api/register', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ token: token, displayName: name, password: p1 })
      });
      var d = await r.json().catch(function () { return {}; });
      if (r.ok) { location.assign('/'); return; }
      showError(d.error || d.detail || 'Could not complete registration.');
    } catch (ex) {
      showError('Could not reach the server.');
    }
    btn.disabled = false; btn.textContent = 'Create account';
  });
"""


_BOOTSTRAP_SCRIPT = """
  var params = new URLSearchParams(location.search);
  var urlToken = params.get('token') || '';
  var tokEl = document.getElementById('tok');
  if (urlToken && tokEl) {
    tokEl.value = urlToken;
    try { history.replaceState(null, '', '/bootstrap'); } catch (e) {}
  }
  var form = document.getElementById('boot');
  var err = document.getElementById('e');

  function showError(msg) {
    err.textContent = msg;
    err.hidden = false;
  }

  fetch('/api/bootstrap/status').then(function (r) { return r.json(); }).then(function (d) {
    if (d && d.needsAdmin === false) location.assign('/');
  }).catch(function () {});

  if (form) form.addEventListener('submit', async function (ev) {
    ev.preventDefault();
    err.hidden = true;
    var p1 = document.getElementById('p1').value;
    var p2 = document.getElementById('p2').value;
    if (p1 !== p2) { showError('The two passwords do not match.'); return; }
    var btn = form.querySelector('button');
    btn.disabled = true; btn.textContent = 'Creating administrator\\u2026';
    try {
      var r = await fetch('/api/bootstrap/admin', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          email: document.getElementById('em').value.trim(),
          displayName: document.getElementById('nm').value.trim(),
          password: p1,
          setupToken: document.getElementById('tok').value.trim()
        })
      });
      var d = await r.json().catch(function () { return {}; });
      if (r.ok) { location.assign('/'); return; }
      showError(d.error || d.detail || 'Could not create administrator account.');
    } catch (ex) {
      showError('Could not reach the server.');
    }
    btn.disabled = false; btn.textContent = 'Create administrator account';
  });
"""


def lab_sign_in_page() -> str:
    head = _SHARED_HEAD.format(title="TexBang", brand="TexBang")
    return (
        head
        + """  <p class=lead>Sign in with your lab email to open your projects.</p>
  <form id=f autocomplete=on>
    <div class=row>
      <label for=em>Email</label>
      <input id=em name=email type=email autocomplete=username autofocus required>
    </div>
    <div class=row>
      <label for=p>Password</label>
      <input id=p name=password type=password autocomplete=current-password required>
    </div>
    <p id=e role=alert hidden></p>
    <button type=submit>Sign in</button>
  </form>
  <p class=aside>Need an account? Ask your lab administrator for a registration link.</p>
</main>
<script>"""
        + _LAB_SIGN_IN_SCRIPT
        + "</script></html>"
    )


def register_page() -> str:
    head = _SHARED_HEAD.format(title="Register · TexBang", brand="TexBang")
    return (
        head
        + """  <p class=lead>Complete your invited lab account.</p>
  <p id=status class=aside>Checking invitation link&hellip;</p>
  <form id=reg hidden autocomplete=on>
    <div class=row>
      <label for=em>Email</label>
      <input id=em name=email type=email readonly>
    </div>
    <p id=role-note class=aside></p>
    <div class=row>
      <label for=nm>Display name</label>
      <input id=nm name=displayName type=text autocomplete=name maxlength=60 required>
    </div>
    <div class=row>
      <label for=p1>Password (at least 8 characters)</label>
      <input id=p1 name=password type=password autocomplete=new-password minlength=8 required>
    </div>
    <div class=row>
      <label for=p2>Confirm password</label>
      <input id=p2 name=confirm type=password autocomplete=new-password minlength=8 required>
    </div>
    <p id=e role=alert hidden></p>
    <button type=submit>Create account</button>
  </form>
</main>
<script>"""
        + _REGISTER_SCRIPT
        + "</script></html>"
    )


def bootstrap_page() -> str:
    head = _SHARED_HEAD.format(title="Initialize · TexBang", brand="TexBang")
    return (
        head
        + """  <p class=lead>Initialize the first lab administrator account.</p>
  <form id=boot autocomplete=on>
    <div class=row>
      <label for=tok>One-time setup token (printed by server startup or stored in bootstrap.token)</label>
      <input id=tok name=setupToken type=text autocomplete=off required>
    </div>
    <div class=row>
      <label for=em>Administrator email</label>
      <input id=em name=email type=email autocomplete=username required>
    </div>
    <div class=row>
      <label for=nm>Display name</label>
      <input id=nm name=displayName type=text autocomplete=name maxlength=60 required>
    </div>
    <div class=row>
      <label for=p1>Password (at least 8 characters)</label>
      <input id=p1 name=password type=password autocomplete=new-password minlength=8 required>
    </div>
    <div class=row>
      <label for=p2>Confirm password</label>
      <input id=p2 name=confirm type=password autocomplete=new-password minlength=8 required>
    </div>
    <p id=e role=alert hidden></p>
    <button type=submit>Create administrator account</button>
  </form>
  <p class=aside>Prefer the terminal? Run <code>./texbang-cli init-admin</code> on the server.</p>
</main>
<script>"""
        + _BOOTSTRAP_SCRIPT
        + "</script></html>"
    )


def all_auth_pages_for_csp() -> list[str]:
    """Return every static auth HTML variant so `_inline_hashes()` hashes all inline scripts."""
    return [lab_sign_in_page(), register_page(), bootstrap_page()]
