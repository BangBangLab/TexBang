"""Standalone HTML pages for unauthenticated login and email-invite registration.

Kept separate from `server/main.py` and hashed dynamically by `_inline_hashes()`
so strict Content-Security-Policy holds for every auth surface. Defaults to
Simplified Chinese (`zh-CN`) with a top-right bilingual toggle synchronized with
`localStorage["texbang.locale"]`.
"""

from __future__ import annotations

_SHARED_HEAD = """<!doctype html><html lang=zh-CN><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>{title}</title>
<script>
  try {{
    var theme = localStorage.getItem('nexttex.theme');
    var preset = localStorage.getItem('texbang.preset');
    var darks = {{'obsidian-ember':1,'forest-velvet':1,'plum-nebula':1,'espresso-gold':1}};
    var mode = (preset && darks[preset]) ? 'dark' : (theme === 'dark' ? 'dark' : 'light');
    document.documentElement.dataset.theme = mode;
    var loc = localStorage.getItem('texbang.locale');
    document.documentElement.lang = (loc === 'en' || loc === 'zh-CN') ? loc : 'zh-CN';
  }} catch (e) {{}}
</script>
<style>
  :root {{
    color-scheme: light;
    --surround:light-dark(#F7F7F8, #151515);
    --surface:light-dark(#FFFFFF, #1B1B1B);
    --surface-2:light-dark(#F5F6F7, #222222);
    --surface-3:light-dark(#E8EAEC, #2A2A2A);
    --ink:light-dark(#1E2226, #F2F2F2);
    --ink-2:light-dark(#393F46, #CCCCCC);
    --ink-3:light-dark(#575F69, #999999);
    --control-line:light-dark(#7E8690, #757575);
    --pen:light-dark(#9B3D0B, #DE9A84);
    --on-pen:light-dark(#FFFFFF, #181818);
    --hint:light-dark(#0D6D69, #75BCA8);
    --error:light-dark(#A84770, #D98CA8);
    --ok:light-dark(#2F7829, #8EB070);
    --tint-a:light-dark(#FEF3E7, #202020);
    --tint-b:light-dark(#F2F3F5, #1D1D1D);
    --tint-c:light-dark(#F8F4EA, #232323);
    --edge:light-dark(#CBD0D6, #383838);
    --ledge:light-dark(#D5D9DF, #0D0D0D);
    --pen-lip:light-dark(#6E2A06, #764B3E);
    --hint-lip:light-dark(#084542, #3B6459);
    --tint-b-lip:light-dark(#C3C8CE, #121212);
  }}
  :root[data-theme="dark"] {{ color-scheme: dark; }}
  :root[data-theme="light"] {{ color-scheme: light; }}
  * {{ box-sizing: border-box; }}
  ::selection {{ background: color-mix(in oklab, var(--pen) 22%, transparent); }}
  body {{ margin:0; min-height:100dvh; display:grid; place-items:center;
          grid-template-columns:minmax(0,1fr);
          background:var(--surround); color:var(--ink);
          font:13.5px/1.55 ui-sans-serif,system-ui,sans-serif; padding:1.5rem; }}
  main {{ position:relative; overflow:hidden; background:var(--surface);
          border:1.5px solid var(--edge); border-radius:14px;
          padding:22px 20px 20px; width:min(24.5rem,100%); min-width:0;
          box-shadow:5px 6px 0 var(--ledge); }}
  main::before {{ content:""; position:absolute; top:0; left:0; right:0; height:5px;
                  background:var(--tint-a);
                  box-shadow:inset 130px 0 0 var(--tint-b), inset -130px 0 0 var(--tint-c); }}
  .top {{ display:flex; align-items:center; gap:9px; position:relative; }}
  h1 {{ font:600 16px/1.3 ui-sans-serif,system-ui,sans-serif; margin:0; letter-spacing:-0.01em; }}
  .lang-btn {{ margin-left:auto; width:auto; margin-top:0; height:26px; padding:0 9px;
               border-radius:7px; background:var(--tint-b); color:var(--ink);
               border:1.5px solid var(--tint-b-lip); box-shadow:0 2px 0 var(--tint-b-lip);
               font-size:12px; font-weight:700; cursor:pointer; }}
  .lang-btn:hover {{ background:var(--tint-c); transform:translateY(-0.5px); }}
  .lang-btn:active {{ transform:translateY(1px); box-shadow:0 1px 0 var(--tint-b-lip); }}
  .lang-tip {{ position:absolute; z-index:1; right:0; top:calc(100% + 8px);
               padding:6px 10px; border-radius:7px; background:var(--ink); color:var(--surface);
               font:500 12px/17px ui-sans-serif,system-ui,sans-serif; pointer-events:none;
               --shade:light-dark(var(--ink),var(--ledge));
               box-shadow:0 2px 4px color-mix(in oklab,var(--shade) 12%,transparent),
                          0 6px 18px color-mix(in oklab,var(--shade) 10%,transparent);
               visibility:hidden; opacity:0; }}
  .lang-tip::before {{ content:""; position:absolute; right:20px; top:0; width:7px; height:7px;
                       border-radius:1px; background:inherit; transform:translateY(-50%) rotate(45deg); }}
  @media (hover:hover) {{
    .lang-btn:hover:not([data-dismissed]) + .lang-tip {{
      visibility:visible; opacity:1; transition:visibility 0s 350ms, opacity 120ms 350ms; }}
  }}
  .lang-btn:focus-visible:not([data-dismissed]) + .lang-tip {{ visibility:visible; opacity:1; transition:none; }}
  @media (prefers-reduced-motion:reduce) {{
    .lang-btn:hover:not([data-dismissed]) + .lang-tip {{ transition:none; }}
  }}
  .lead {{ color:var(--ink-2); margin:8px 0 14px; font-size:12.5px; }}
  .row {{ margin-top:11px; }}
  label {{ display:block; font-size:12.5px; color:var(--ink-2); font-weight:500; margin-bottom:4px; }}
  input {{ width:100%; padding:7px 10px; font:inherit; color:var(--ink);
           background:var(--surface-2); border:1.5px solid var(--control-line);
           border-radius:7px; box-shadow:inset 0 2px 0 var(--surface-3); }}
  input[readonly] {{ background:var(--surround); color:var(--ink-2); box-shadow:none; }}
  input:focus-visible, button:focus-visible {{
    outline:2px solid var(--hint); outline-offset:2px; }}
  button[type=submit] {{ margin-top:16px; width:100%; height:34px; font:inherit;
            font-weight:600; color:var(--on-pen); background:var(--pen);
            border:1.5px solid var(--pen-lip); border-radius:8px;
            box-shadow:0 3px 0 var(--pen-lip); cursor:pointer;
            transition:transform 90ms ease, box-shadow 90ms ease; }}
  button[type=submit]:hover:not([disabled]) {{ background:color-mix(in oklab, var(--pen) 92%, var(--ink));
                                  transform:translateY(-1px);
                                  box-shadow:0 4px 0 var(--pen-lip); }}
  button[type=submit]:active:not([disabled]) {{ transform:translateY(2px);
                                   box-shadow:0 1px 0 var(--pen-lip); }}
  button[type=submit][disabled] {{ background:var(--surface-3); color:var(--ink-3);
                      border-color:var(--edge); box-shadow:none; cursor:default; }}
  .alt-btn {{ display:flex; align-items:center; justify-content:center; margin-top:10px;
              width:100%; height:34px; font:inherit; font-weight:600; text-decoration:none;
              color:var(--ink); background:var(--tint-a);
              border:1.5px solid var(--edge); border-radius:8px;
              box-shadow:0 3px 0 var(--ledge); cursor:pointer;
              transition:transform 90ms ease, box-shadow 90ms ease; }}
  .alt-btn:hover {{ background:var(--tint-c); transform:translateY(-1px);
                    box-shadow:0 4px 0 var(--ledge); }}
  .alt-btn:active {{ transform:translateY(2px); box-shadow:0 1px 0 var(--ledge); }}
  .alt-btn:focus-visible {{ outline:2px solid var(--hint); outline-offset:2px; }}
  .ok-box {{ margin:12px 0 0; padding:10px 12px; border-radius:8px;
             background:var(--tint-b); border:1.5px solid var(--tint-b-lip);
             color:var(--ok); font-size:12.5px; font-weight:500; }}
  .back-link {{ color:var(--pen); font-weight:600; text-decoration:none; }}
  .back-link:hover {{ text-decoration:underline; }}
  p {{ margin:10px 0 0; }}
  .aside {{ color:var(--ink-3); font-size:12.5px; }}
  #e {{ color:var(--error); font-size:12.5px; margin:8px 0 0; font-weight:500; }}
  .logo-pen-hi {{ fill:color-mix(in oklab, var(--pen) 74%, white); }}
  .logo-pen-mid {{ fill:var(--pen); }}
  .logo-pen-lo {{ fill:color-mix(in oklab, var(--pen) 82%, black); }}
  .logo-pen-lip {{ fill:var(--pen-lip); }}
  .logo-hint-hi {{ fill:color-mix(in oklab, var(--hint) 72%, white); }}
  .logo-hint-lo {{ fill:var(--hint); }}
  .logo-hint-lip {{ fill:var(--hint-lip); }}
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
    <button type=button id=lang-toggle class=lang-btn data-testid=lang-switcher aria-describedby=lang-tip>中文</button>
    <span id=lang-tip class=lang-tip role=tooltip data-zh="Switch to English" data-en="切换为简体中文"></span>
  </div>
"""

_LOCALE_RUNTIME = """
  function getLocale() {
    try {
      var v = localStorage.getItem('texbang.locale');
      return (v === 'en' || v === 'zh-CN') ? v : 'zh-CN';
    } catch (e) { return 'zh-CN'; }
  }
  function tr(zh, en) { return getLocale() === 'en' ? en : zh; }
  function setMessage(el, zh, en) {
    el.dataset.zh = zh;
    el.dataset.en = en;
    el.textContent = tr(zh, en);
  }
  function applyI18n() {
    var loc = getLocale();
    document.documentElement.lang = loc;
    var nodes = document.querySelectorAll('[data-zh]');
    for (var i = 0; i < nodes.length; i++) {
      var el = nodes[i];
      el.textContent = loc === 'en' ? el.getAttribute('data-en') : el.getAttribute('data-zh');
    }
    var btn = document.getElementById('lang-toggle');
    if (btn) {
      btn.textContent = loc === 'en' ? 'EN' : '中文';
    }
  }
  var langBtn = document.getElementById('lang-toggle');
  function hideHint() { langBtn.dataset.dismissed = ''; }
  function allowHint() { delete langBtn.dataset.dismissed; }
  if (langBtn) {
    langBtn.addEventListener('pointerenter', allowHint);
    langBtn.addEventListener('focus', allowHint);
    document.addEventListener('keydown', function (ev) { if (ev.key === 'Escape') hideHint(); });
    langBtn.addEventListener('click', function () {
      hideHint();
      var next = getLocale() === 'en' ? 'zh-CN' : 'en';
      try { localStorage.setItem('texbang.locale', next); } catch (e) {}
      applyI18n();
    });
  }
  applyI18n();
"""

_LAB_SIGN_IN_SCRIPT = (
    _LOCALE_RUNTIME
    + """
  var f = document.getElementById('f');
  if (f) f.addEventListener('submit', async function (ev) {
    ev.preventDefault();
    var e = document.getElementById('e'), b = f.querySelector('button[type=submit]');
    e.hidden = true; b.disabled = true; b.textContent = tr('正在登录\\u2026', 'Signing in\\u2026');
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
      e.textContent = d.error || d.detail || tr('登录失败，请检查邮箱与密码。', 'Could not sign in.');
      e.hidden = false;
    } catch (err) {
      e.textContent = tr('无法连接服务器。', 'Could not reach the server.');
      e.hidden = false;
    }
    b.disabled = false; b.textContent = tr('登录', 'Sign in');
    var p = document.getElementById('p');
    if (p) p.select();
  });
"""
)

_REGISTER_SCRIPT = (
    _LOCALE_RUNTIME
    + """
  var params = new URLSearchParams(location.search);
  var token = params.get('token') || '';
  var form = document.getElementById('reg');
  var linkStatus = document.getElementById('status');
  var err = document.getElementById('e');
  var emailEl = document.getElementById('em');
  var roleEl = document.getElementById('role-note');

  function showError(msg) {
    err.textContent = msg;
    err.hidden = false;
  }

  async function init() {
    if (!token) {
      setMessage(linkStatus, '请打开完整的注册链接。', 'Open the full registration link.');
      return;
    }
    try {
      var r = await fetch('/api/register/preview?token=' + encodeURIComponent(token));
      var d = await r.json().catch(function () { return {}; });
      if (r.status === 404 || r.status === 410) {
        setMessage(linkStatus, '注册链接已失效，请重新获取。', 'This registration link is no longer valid. Request a new link.');
        return;
      }
      if (!r.ok || !d.email) {
        setMessage(linkStatus, '无法验证注册链接，请稍后重试。', 'Could not verify the registration link. Try again later.');
        return;
      }
      emailEl.value = d.email;
      roleEl.hidden = d.role !== 'admin';
      linkStatus.hidden = true;
      form.hidden = false;
      var nm = document.getElementById('nm');
      if (nm) nm.focus();
    } catch (ex) {
      setMessage(linkStatus, '无法连接服务器，请稍后重试。', 'Could not reach the server. Try again later.');
    }
  }
  init();

  form.addEventListener('submit', async function (ev) {
    ev.preventDefault();
    err.hidden = true;
    var name = document.getElementById('nm').value.trim();
    var p1 = document.getElementById('p1').value;
    var p2 = document.getElementById('p2').value;
    if (p1 !== p2) { showError(tr('两次输入的密码不一致。', 'The two passwords do not match.')); return; }
    var btn = form.querySelector('button[type=submit]');
    btn.disabled = true; btn.textContent = tr('正在创建账号\\u2026', 'Creating account\\u2026');
    try {
      var r = await fetch('/api/register', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ token: token, displayName: name, password: p1 })
      });
      var d = await r.json().catch(function () { return {}; });
      if (r.ok) { location.assign('/'); return; }
      showError(d.error || d.detail || tr('无法完成注册。', 'Could not complete registration.'));
    } catch (ex) {
      showError(tr('无法连接服务器。', 'Could not reach the server.'));
    }
    btn.disabled = false; btn.textContent = tr('创建账号', 'Create account');
  });
"""
)


_BOOTSTRAP_SCRIPT = (
    _LOCALE_RUNTIME
    + """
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
    if (p1 !== p2) { showError(tr('两次输入的密码不一致。', 'The two passwords do not match.')); return; }
    var btn = form.querySelector('button[type=submit]');
    btn.disabled = true; btn.textContent = tr('正在创建管理员\\u2026', 'Creating administrator\\u2026');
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
      showError(d.error || d.detail || tr('无法创建管理员账号。', 'Could not create administrator account.'));
    } catch (ex) {
      showError(tr('无法连接服务器。', 'Could not reach the server.'));
    }
    btn.disabled = false; btn.textContent = tr('创建管理员账号', 'Create administrator account');
  });
"""
)


_SELF_REGISTER_SCRIPT = (
    _LOCALE_RUNTIME
    + """
  var form = document.getElementById('sf');
  var err = document.getElementById('e');
  var ok = document.getElementById('ok');

  function showError(zh, en) {
    ok.hidden = true;
    setMessage(err, zh, en);
    err.hidden = false;
  }

  function mailUnavailable() {
    showError('暂时无法发送注册链接，请联系管理员。', 'Registration emails are unavailable. Contact your administrator.');
  }

  fetch('/api/register/status').then(function (r) { return r.json(); }).then(function (d) {
    if (d && d.allowSelfRegister === false) { location.assign('/'); return; }
    if (d && d.smtpConfigured === false && ok.hidden) mailUnavailable();
  }).catch(function () {});

  if (form) form.addEventListener('submit', async function (ev) {
    ev.preventDefault();
    err.hidden = true;
    ok.hidden = true;
    var email = document.getElementById('em').value.trim();
    var btn = form.querySelector('button[type=submit]');
    btn.disabled = true;
    setMessage(btn, '正在发送…', 'Sending…');
    try {
      var r = await fetch('/api/register/request', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ email: email })
      });
      if (r.ok) {
        setMessage(ok, '若该邮箱可注册，请查收邮件并在 24 小时内完成注册。',
          'If this email is eligible, check your inbox and complete registration within 24 hours.');
        ok.hidden = false;
        btn.disabled = false;
        setMessage(btn, '重新发送注册链接', 'Resend registration link');
        return;
      }
      if (r.status === 503) mailUnavailable();
      else if (r.status === 429) showError('请求过于频繁，请稍后重试。', 'Too many requests. Try again later.');
      else if (r.status === 400) showError('请输入有效的邮箱地址。', 'Enter a valid email address.');
      else showError('无法发送注册链接，请稍后重试。', 'Could not send a registration link. Try again later.');
    } catch (ex) {
      showError('无法连接服务器。', 'Could not reach the server.');
    }
    btn.disabled = false;
    setMessage(btn, '发送注册链接', 'Send registration link');
  });
"""
)


def lab_sign_in_page(*, allow_self_register: bool = False) -> str:
    head = _SHARED_HEAD.format(title="TexBang", brand="TexBang")
    signup_block = (
        """  <a id=signup-link class=alt-btn href="/signup" data-testid="self-register-link" data-zh="注册新账号" data-en="Create an account">注册新账号</a>"""
        if allow_self_register
        else """  <p class=aside data-zh="没有账号？请联系管理员获取邀请。" data-en="Need an account? Ask your administrator for an invitation.">没有账号？请联系管理员获取邀请。</p>"""
    )
    return (
        head
        + """  <form id=f autocomplete=on>
    <div class=row>
      <label for=em data-zh="邮箱" data-en="Email">邮箱</label>
      <input id=em name=email type=email autocomplete=username autofocus required>
    </div>
    <div class=row>
      <label for=p data-zh="密码" data-en="Password">密码</label>
      <input id=p name=password type=password autocomplete=current-password required>
    </div>
    <p id=e role=alert hidden></p>
    <button type=submit data-zh="登录" data-en="Sign in">登录</button>
  </form>
"""
        + signup_block
        + """
</main>
<script>"""
        + _LAB_SIGN_IN_SCRIPT
        + "</script></html>"
    )


def self_register_page() -> str:
    head = _SHARED_HEAD.format(title="注册账号 · TexBang", brand="TexBang")
    return (
        head
        + """  <form id=sf autocomplete=on>
    <div class=row>
      <label for=em data-zh="邮箱" data-en="Email">邮箱</label>
      <input id=em name=email type=email autocomplete=email autofocus required>
    </div>
    <p id=e role=alert hidden></p>
    <p id=ok class=ok-box role=status hidden></p>
    <button type=submit data-zh="发送注册链接" data-en="Send registration link">发送注册链接</button>
  </form>
  <p class=aside><a class=back-link href="/" data-zh="← 返回登录" data-en="← Back to sign in">← 返回登录</a></p>
</main>
<script>"""
        + _SELF_REGISTER_SCRIPT
        + "</script></html>"
    )


def register_page() -> str:
    head = _SHARED_HEAD.format(title="注册 · TexBang", brand="TexBang")
    return (
        head
        + """  <p id=status class=aside role=status data-zh="正在验证注册链接…" data-en="Checking registration link…">正在验证注册链接…</p>
  <form id=reg hidden autocomplete=on>
    <div class=row>
      <label for=em data-zh="邮箱" data-en="Email">邮箱</label>
      <input id=em name=email type=email readonly>
    </div>
    <p id=role-note class=aside hidden data-zh="你受邀成为管理员。" data-en="You’ve been invited to be an administrator.">你受邀成为管理员。</p>
    <div class=row>
      <label for=nm data-zh="显示名称" data-en="Display name">显示名称</label>
      <input id=nm name=displayName type=text autocomplete=name maxlength=60 required>
    </div>
    <div class=row>
      <label for=p1 data-zh="密码（至少 8 位）" data-en="Password (at least 8 characters)">密码（至少 8 位）</label>
      <input id=p1 name=password type=password autocomplete=new-password minlength=8 required>
    </div>
    <div class=row>
      <label for=p2 data-zh="确认密码" data-en="Confirm password">确认密码</label>
      <input id=p2 name=confirm type=password autocomplete=new-password minlength=8 required>
    </div>
    <p id=e role=alert hidden></p>
    <button type=submit data-zh="创建账号" data-en="Create account">创建账号</button>
  </form>
</main>
<script>"""
        + _REGISTER_SCRIPT
        + "</script></html>"
    )


def bootstrap_page() -> str:
    head = _SHARED_HEAD.format(title="初始化 · TexBang", brand="TexBang")
    return (
        head
        + """  <p class=lead data-zh="初始化首位实验室管理员账号。" data-en="Initialize the first lab administrator account.">初始化首位实验室管理员账号。</p>
  <form id=boot autocomplete=on>
    <div class=row>
      <label for=tok data-zh="一次性初始化令牌（由服务端启动输出或位于 bootstrap.token）" data-en="One-time setup token (printed by server startup or stored in bootstrap.token)">一次性初始化令牌（由服务端启动输出或位于 bootstrap.token）</label>
      <input id=tok name=setupToken type=text autocomplete=off required>
    </div>
    <div class=row>
      <label for=em data-zh="管理员邮箱" data-en="Administrator email">管理员邮箱</label>
      <input id=em name=email type=email autocomplete=username required>
    </div>
    <div class=row>
      <label for=nm data-zh="显示名称" data-en="Display name">显示名称</label>
      <input id=nm name=displayName type=text autocomplete=name maxlength=60 required>
    </div>
    <div class=row>
      <label for=p1 data-zh="密码（至少 8 位）" data-en="Password (at least 8 characters)">密码（至少 8 位）</label>
      <input id=p1 name=password type=password autocomplete=new-password minlength=8 required>
    </div>
    <div class=row>
      <label for=p2 data-zh="确认密码" data-en="Confirm password">确认密码</label>
      <input id=p2 name=confirm type=password autocomplete=new-password minlength=8 required>
    </div>
    <p id=e role=alert hidden></p>
    <button type=submit data-zh="创建管理员账号" data-en="Create administrator account">创建管理员账号</button>
  </form>
</main>
<script>"""
        + _BOOTSTRAP_SCRIPT
        + "</script></html>"
    )


def all_auth_pages_for_csp() -> list[str]:
    """Return every static auth HTML variant so `_inline_hashes()` hashes all inline scripts."""
    return [
        lab_sign_in_page(allow_self_register=False),
        lab_sign_in_page(allow_self_register=True),
        self_register_page(),
        register_page(),
        bootstrap_page(),
    ]
