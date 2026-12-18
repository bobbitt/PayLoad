/* PayLoad client script. Display-only: the server's persisted timestamps are authoritative. */
(function () {
  'use strict';

  // Confirmation for destructive / consequential actions.
  document.addEventListener('click', function (e) {
    var el = e.target.closest('[data-confirm]');
    if (el && !window.confirm(el.getAttribute('data-confirm'))) { e.preventDefault(); }
  });

  // Prevent double submits (repeat taps / retries).
  document.addEventListener('submit', function (e) {
    var form = e.target;
    if (form.dataset.submitting === '1') { e.preventDefault(); return; }
    form.dataset.submitting = '1';
    form.querySelectorAll('button[type=submit]').forEach(function (b) { b.classList.add('busy'); });
  });
  window.addEventListener('pageshow', function () {
    document.querySelectorAll('form[data-submitting]').forEach(function (f) {
      delete f.dataset.submitting;
      f.querySelectorAll('.busy').forEach(function (b) { b.classList.remove('busy'); });
    });
  });

  // Warn before leaving a form with unsaved changes.
  var dirty = false;
  document.querySelectorAll('form[data-unsaved-warning]').forEach(function (form) {
    form.addEventListener('input', function () { dirty = true; });
    form.addEventListener('change', function () { dirty = true; });
    form.addEventListener('submit', function () { dirty = false; });
  });
  window.addEventListener('beforeunload', function (e) {
    if (dirty) { e.preventDefault(); e.returnValue = ''; }
  });

  // New-account form: preselect the browser's timezone.
  document.querySelectorAll('form[data-autotz]').forEach(function (form) {
    var select = form.querySelector('select[name=timezone]');
    try {
      var tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
      if (select && tz && Array.prototype.some.call(select.options, function (o) { return o.value === tz; })) {
        select.value = tz;
      }
    } catch (err) { /* keep the default */ }
  });

  // Details toggle on the live entry card.
  var toggle = document.querySelector('[data-toggle-details]');
  if (toggle) {
    toggle.addEventListener('click', function () {
      var d = document.querySelector('.details');
      if (d) { d.hidden = !d.hidden; }
    });
  }

  // Live timer. Baselines come from the server; the browser only adds wall-clock time since they were received,
  // so it stays correct after the tab was throttled or the phone slept. It re-syncs with the server regularly.
  var live = document.getElementById('live');
  if (!live) { return; }
  var base = {};
  function load(status, elapsed, paused) {
    base = { status: status, elapsed: elapsed, paused: paused, at: Date.now() };
  }
  load(live.dataset.status, parseFloat(live.dataset.elapsed), parseFloat(live.dataset.paused));
  var rate = parseFloat(live.dataset.rate);

  function fmt(sec) {
    sec = Math.max(0, Math.floor(sec));
    var h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60;
    return h + ':' + String(m).padStart(2, '0') + ':' + String(s).padStart(2, '0');
  }
  function money(v) {
    return '$' + (Math.round(v * 100) / 100).toLocaleString('en-CA', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }
  function set(name, text) {
    var el = live.querySelector('[data-live=' + name + ']');
    if (el) { el.textContent = text; }
  }
  function render() {
    var dt = (Date.now() - base.at) / 1000;
    var elapsed = base.elapsed + dt;
    var paused = base.paused + (base.status === 'paused' ? dt : 0);
    var billable = Math.max(0, elapsed - paused);
    set('elapsed', fmt(elapsed));
    set('paused', fmt(paused));
    set('billable', fmt(billable));
    set('value', money(rate * billable / 3600));
  }
  var lastInput = Date.now();
  ['pointerdown', 'keydown', 'touchstart', 'scroll'].forEach(function (ev) {
    document.addEventListener(ev, function () { lastInput = Date.now(); }, { passive: true });
  });
  function sync() {
    if (Date.now() - lastInput > 15 * 60 * 1000) { return; }  // idle tab: let the server session expire
    fetch(live.dataset.pollUrl, { credentials: 'same-origin', headers: { Accept: 'application/json' } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d) { return; }
        if (d.status === 'none' || d.status !== base.status) { window.location.reload(); return; }
        load(d.status, d.elapsed, d.paused);
        render();
      })
      .catch(function () { /* offline: keep ticking from the last baseline */ });
  }
  render();
  setInterval(render, 250);
  setInterval(sync, 30000);
  document.addEventListener('visibilitychange', function () { if (!document.hidden) { lastInput = Date.now(); render(); sync(); } });
})();
