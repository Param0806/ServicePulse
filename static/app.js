(() => {
  const TOKEN_KEY = 'servicepulse_token';
  const getToken = () => localStorage.getItem(TOKEN_KEY);
  const setToken = (token) => localStorage.setItem(TOKEN_KEY, token);
  const clearToken = () => localStorage.removeItem(TOKEN_KEY);
  const esc = (text) => String(text ?? '').replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  function requireAuth() { if (!getToken()) location.replace('/index.html'); }
  async function apiFetch(path, options = {}) {
    const route = '/' + path.replace(/^\/+/, '');
    const url = route.startsWith('/api/v1/') ? route : `/api/v1${route}`;
    const headers = {...(options.headers || {})};
    if (getToken()) headers.Authorization = `Bearer ${getToken()}`;
    if (options.body != null) headers['Content-Type'] = 'application/json';
    const response = await fetch(url, {...options, headers});
    // Failed sign-in must stay on this page and show its 401 message, even if a stale token exists.
    // Only protected API requests should clear the stored token and redirect to sign-in.
    if (response.status === 401 && getToken() && !url.includes('/auth/login') && !url.includes('/auth/register')) { clearToken(); location.replace('/index.html'); }
    if (response.status === 429) { const e = new Error('Too many login attempts.'); e.retryAfter = Number(response.headers.get('Retry-After') || 60); throw e; }
    if (!response.ok) { let data = {}; try { data = await response.json(); } catch {} throw new Error(data.detail || `Request failed (${response.status}).`); }
    return response.status === 204 ? null : response.json();
  }
  const byId = (id) => document.getElementById(id);
  const failPanel = (id, error) => { const node = byId(id); if (node) node.innerHTML = `<p class="panel-error">${esc(error.message)}</p>`; };

  if (byId('auth-form')) {
    const form = byId('auth-form'), message = byId('message'), submit = byId('submit-button');
    let mode = 'login';
    const oauthMessages = {state_invalid:'Sign-in expired. Please try again.',no_verified_email:'Your GitHub account has no verified email address.',email_exists:'An account with this email already exists. Sign in with your password.'};
    const hash = new URLSearchParams(location.hash.slice(1));
    if (hash.has('token')) { setToken(hash.get('token')); history.replaceState(null, '', location.pathname); location.replace('/dashboard.html'); return; }
    const query = new URLSearchParams(location.search);
    if (query.has('error')) { message.textContent = oauthMessages[query.get('error')] || 'GitHub sign-in failed. Please try again.'; history.replaceState(null, '', location.pathname); }
    else if (getToken()) { location.replace('/dashboard.html'); return; }
    byId('github-login')?.setAttribute('href', '/api/v1/auth/github/login');
    const toggle = byId('register');
    toggle?.addEventListener('click', () => { mode = mode === 'login' ? 'register' : 'login'; toggle.textContent = mode === 'login' ? 'Create an account' : 'Sign in instead'; byId('form-title').textContent = mode === 'login' ? 'Good to see you.' : 'Start with a clear view.'; });
    form.addEventListener('submit', async (event) => {
      event.preventDefault(); message.textContent = ''; submit.disabled = true;
      const data = Object.fromEntries(new FormData(form));
      try {
        if (mode === 'register') { await apiFetch('/auth/register', {method:'POST', body:JSON.stringify(data)}); mode = 'login'; }
        const result = await apiFetch('/auth/login', {method:'POST', body:JSON.stringify(data)}); setToken(result.access_token); location.replace('/dashboard.html');
      } catch (error) { message.textContent = error.retryAfter ? `Too many login attempts. Try again in ${Math.max(1, Math.ceil(error.retryAfter / 60))} minutes.` : error.message; }
      finally { submit.disabled = false; }
    });
    submit.disabled = false;
    return;
  }

  if (!byId('dashboard-root')) return;
  requireAuth();
  let chart = null, endpoints = [];
  const labels = {total:'endpoints_total',up:'endpoints_up',down:'endpoints_down',open:'open_incidents',uptime:'avg_uptime_24h',ssl:'ssl_expiring_30d'};
  function renderSummary(data) {
    byId('summary-error').textContent = '';
    for (const [id, key] of Object.entries(labels)) {
      const value = data[key];
      byId(`card-${id}`).textContent = value == null ? '—' : id === 'uptime' ? `${value}%` : value;
    }
  }
  function renderEndpoints(items) {
    endpoints = items; const body = byId('endpoints-body');
    if (!items.length) { body.innerHTML = '<tr><td colspan="7"><div class="workspace-empty">No monitors yet. <a href="#add-monitor">Add your first monitor</a></div></td></tr>'; return; }
    body.innerHTML = items.map(e => `<tr data-id="${esc(e.id)}"><td><strong>${esc(e.name)}</strong><small>${esc(e.url)}</small>${e.last_error ? `<small class="error-text">${esc(e.last_error)}</small>` : ''}</td><td><span class="status ${esc(e.status)}">${esc(e.status)}</span></td><td>${e.uptime_24h == null ? '—' : `${e.uptime_24h}%`}</td><td>${e.avg_latency_24h_ms == null ? '—' : `${e.avg_latency_24h_ms} ms`}</td><td>${e.ssl_days_left == null ? '—' : `${e.ssl_days_left} days`}</td><td>${e.channel_count ?? 0}</td><td><button data-action="edit" data-id="${esc(e.id)}">Edit</button> <button data-action="toggle" data-id="${esc(e.id)}">${e.is_active ? 'Pause' : 'Resume'}</button> <button data-action="delete" data-id="${esc(e.id)}">Delete</button></td></tr>`).join('');
  }
  function renderLatencyChart(data) {
    const series = data.series || []; const canvas = byId('latency-chart');
    const hasMeasurements = series.some(item => item.points.some(point => !point.down && point.avg_ms != null));
    const showChart = hasMeasurements && Boolean(window.Chart);
    canvas.parentElement.hidden = !showChart;
    const message = byId('latency-empty');
    message.hidden = showChart;
    message.textContent = hasMeasurements ? 'The response time chart is unavailable.' : 'No response times recorded in the last 24 hours.';
    if (!showChart) return;
    if (window.Chart && canvas) {
      const labels = [...new Set(series.flatMap(s => s.points.map(p => p.bucket)))].sort();
      const datasets = series.map((s, i) => { const map = new Map(s.points.map(p=>[p.bucket,p.down ? null : p.avg_ms])); return {label:s.name, data:labels.map(x=>map.get(x) ?? null), spanGaps:false, borderColor:['#167d66','#d16b46','#4868a8','#bd8b24','#835ca8'][i%5], tension:.2, pointRadius:1}; });
      if (!chart) chart = new Chart(canvas, {type:'line',data:{labels:labels.map(x=>new Date(x).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'})),datasets},options:{maintainAspectRatio:false,scales:{y:{beginAtZero:true,title:{display:true,text:'ms'}}}}});
      else { chart.data.labels = labels.map(x=>new Date(x).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'})); chart.data.datasets = datasets; chart.update(); }
    }
  }
  function renderIncidents(items) {
    byId('incidents-list').innerHTML = items.length ? items.map(i => `<article><strong>${esc(i.endpoint_name)}</strong> · ${esc(new Date(i.started_at).toLocaleString())} · ${i.resolved_at ? esc(`${i.duration_seconds ?? 0}s`) : 'ongoing'}<p>${esc(i.root_cause)}</p></article>`).join('') : 'No incidents. Everything has been up.';
  }
  function renderNotifications(items) { byId('notifications-list').innerHTML = items.length ? items.map(n => `<article>${esc(n.event)} · ${esc(n.endpoint_name)} · ${esc(n.channel_type)} ${esc(n.channel_target_snapshot)} · ${esc(n.status)}</article>`).join('') : 'No notifications sent yet.'; }
  function renderChannels(items) {
    byId('channels-panel').innerHTML = items.length
      ? items.map(c => `<article class="channel-row"><div><strong>${c.type === 'email' ? 'Email' : 'Webhook'}</strong><span>${esc(c.target)}</span></div><button type="button" class="delete-button" data-channel-delete="${esc(c.id)}">Delete</button></article>`).join('')
      : '<p class="workspace-empty">No channels configured. Add an email address or webhook to receive alerts.</p>';
    byId('channels-panel').querySelectorAll('[data-channel-delete]').forEach(b => b.addEventListener('click', async () => { try { await apiFetch(`/channels/${b.dataset.channelDelete}`,{method:'DELETE'}); await loadChannels(); } catch(e) { byId('flash').textContent=e.message; } }));
    const choices = byId('ep-channels');
    const selected = new Set([...choices.querySelectorAll(':checked')].map(input => input.value));
    choices.innerHTML = items.map(c=>`<label><input type="checkbox" name="channel_ids" value="${esc(c.id)}" ${selected.has(c.id) ? 'checked' : ''}> ${esc(c.type)} · ${esc(c.target)}</label>`).join('') || 'No channels available.';
  }
  byId('ch-type').addEventListener('change', () => {
    const email = byId('ch-type').value === 'email';
    byId('ch-target-label').textContent = email ? 'Account email' : 'Webhook URL';
    byId('ch-target').type = email ? 'email' : 'url';
    byId('ch-target').placeholder = email ? 'you@example.com' : 'https://example.com/webhook';
  });
  byId('channel-form').addEventListener('submit', async event => {
    event.preventDefault();
    const button = byId('ch-add');
    button.disabled = true;
    try {
      const channel = await apiFetch('/channels', {method:'POST', body:JSON.stringify({
        type: byId('ch-type').value, target: byId('ch-target').value.trim(),
      })});
      byId('ch-target').value = '';
      byId('flash').textContent = channel.secret ? `Webhook secret (shown once): ${channel.secret}` : 'Email channel added.';
      await loadChannels();
    } catch (error) {
      byId('flash').textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
  async function loadChannels() { renderChannels(await apiFetch('/channels')); }
  async function refreshAll() {
    const jobs = [
      ['summary-error', async()=>renderSummary(await apiFetch('/dashboard/summary'))],
      ['endpoints-body', async()=>renderEndpoints(await apiFetch('/endpoints'))],
      ['latency-chart', async()=>renderLatencyChart(await apiFetch('/dashboard/latency?hours=24'))],
      ['incidents-list', async()=>renderIncidents(await apiFetch('/incidents?limit=50'))],
      ['notifications-list', async()=>renderNotifications(await apiFetch('/notifications?limit=50'))],
      ['channels-panel', loadChannels],
    ];
    const results = await Promise.allSettled(jobs.map(job => job[1]()));
    results.forEach((result, index) => {
      if (result.status !== 'rejected') return;
      const panel = jobs[index][0];
      if (panel === 'latency-chart') {
        byId(panel).parentElement.hidden = true;
        byId('latency-empty').hidden = false;
        byId('latency-empty').textContent = result.reason.message;
      } else if (panel === 'endpoints-body') {
        byId(panel).innerHTML = `<tr><td colspan="7"><div class="workspace-empty">${esc(result.reason.message)}</div></td></tr>`;
      } else {
        failPanel(panel, result.reason);
      }
    });
  }
  function startAutoRefresh() { refreshAll(); window.setInterval(()=>{ if(!document.hidden) refreshAll(); },15000); }
  byId('add-endpoint-form')?.addEventListener('submit', async (event) => {
    event.preventDefault(); const form = event.currentTarget; const values = Object.fromEntries(new FormData(form)); values.interval_seconds = Number(values.interval_seconds);
    try { const endpoint = await apiFetch('/endpoints',{method:'POST',body:JSON.stringify({name:values.name,url:values.url,interval_seconds:values.interval_seconds})}); const ids = [...form.querySelectorAll('[name="channel_ids"]:checked')].map(x=>x.value); if(ids.length) await apiFetch(`/endpoints/${endpoint.id}/channels`,{method:'PUT',body:JSON.stringify({channel_ids:ids})}); form.reset(); byId('flash').textContent='Endpoint added.'; await refreshAll(); } catch(e) { byId('flash').textContent=e.message; }
  });
  byId('endpoints-body')?.addEventListener('click', async (event) => {
    const b = event.target.closest('[data-action]'); if(!b) return; const e = endpoints.find(x=>x.id===b.dataset.id); if(!e) return;
    try {
      if(b.dataset.action==='toggle') await apiFetch(`/endpoints/${e.id}`,{method:'PATCH',body:JSON.stringify({is_active:!e.is_active})});
      if(b.dataset.action==='delete' && confirm(`Delete ${e.name}?`)) await apiFetch(`/endpoints/${e.id}`,{method:'DELETE'});
      if(b.dataset.action==='edit') { const name=prompt('Endpoint name',e.name); if(name) await apiFetch(`/endpoints/${e.id}`,{method:'PATCH',body:JSON.stringify({name})}); }
      await refreshAll();
    } catch(error) { byId('flash').textContent=error.message; }
  });
  byId('logout-btn')?.addEventListener('click',()=>{clearToken();location.replace('/index.html');});
  startAutoRefresh();
})();
