from __future__ import annotations


def render_status_dashboard() -> str:
    return """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Mavuno import status</title>
  <style>
    :root { color-scheme: light; --ink:#16251f; --muted:#65736d; --paper:#f5f7f4; --card:#fff; --line:#dfe6e1; }
    * { box-sizing: border-box; }
    body { margin:0; background:var(--paper); color:var(--ink); font:15px/1.45 system-ui,-apple-system,sans-serif; }
    main { width:min(1040px, calc(100% - 32px)); margin:48px auto; }
    header { display:flex; align-items:end; justify-content:space-between; gap:24px; margin-bottom:24px; }
    h1 { margin:0; font-size:clamp(26px,4vw,38px); letter-spacing:-.03em; }
    .subtitle,.updated,.empty { color:var(--muted); }
    .subtitle { margin:6px 0 0; }
    .auth { display:flex; gap:8px; }
    input,button { border:1px solid var(--line); border-radius:8px; padding:9px 11px; font:inherit; }
    button { cursor:pointer; background:#173f31; color:#fff; border-color:#173f31; }
    #message { min-height:22px; margin:0 0 12px; color:#a23a2a; }
    .grid { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:16px; }
    section { background:var(--card); border:1px solid var(--line); border-radius:14px; padding:20px; box-shadow:0 8px 28px rgba(26,52,42,.05); }
    .section-head { display:flex; justify-content:space-between; align-items:baseline; margin-bottom:18px; }
    h2 { margin:0; font-size:17px; }
    .total { font-size:28px; font-weight:700; }
    .row { margin-top:14px; }
    .label { display:flex; justify-content:space-between; margin-bottom:5px; }
    .name { text-transform:capitalize; }
    .track { height:8px; background:#edf1ee; border-radius:99px; overflow:hidden; }
    .bar { height:100%; border-radius:99px; background:#6f8f80; }
    .success .bar,.stored .bar { background:#2f8f63; }
    .failed .bar { background:#c95042; }
    .queued .bar,.received .bar,.processing .bar { background:#d39a32; }
    .retrying .bar { background:#9670c9; }
    .skipped .bar { background:#82908a; }
    footer { margin-top:18px; display:flex; justify-content:space-between; gap:16px; }
    @media (max-width:760px) { header { align-items:start; flex-direction:column; } .grid { grid-template-columns:1fr; } .auth { width:100%; } input { min-width:0; flex:1; } }
  </style>
</head>
<body>
<main>
  <header>
    <div><h1>Import status</h1><p class="subtitle">Mavuno record and image processing at a glance</p></div>
    <form class="auth" id="auth-form"><input id="api-key" type="password" autocomplete="off" placeholder="API key (if required)"><button>Refresh</button></form>
  </header>
  <p id="message" role="alert"></p>
  <div class="grid" id="dashboard"></div>
  <footer><span class="updated" id="updated">Loading…</span><span class="updated">Refreshes every 30 seconds</span></footer>
</main>
<script>
const titles={imports:'Imports',image_actions:'Image actions',staging_records:'Staging records'};
const order=['failed','retrying','processing','queued','received','success','skipped','stored'];
const expected={imports:['received','queued','processing','retrying','success','skipped','failed'],image_actions:['queued','success','failed'],staging_records:['stored']};
const escapeHtml=value=>String(value).replace(/[&<>"']/g,ch=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#039;'}[ch]));
function rows(group,key){
  const statuses=[...new Set([...expected[key],...Object.keys(group.counts)])];
  const entries=statuses.map(status=>[status,group.counts[status]||0]).sort(([a],[b])=>{
    const ai=order.indexOf(a),bi=order.indexOf(b); return (ai<0?99:ai)-(bi<0?99:bi)||a.localeCompare(b);
  });
  if(!entries.length)return '<p class="empty">No records yet</p>';
  const max=Math.max(...entries.map(([,count])=>count),1);
  return entries.map(([status,count])=>`<div class="row ${escapeHtml(status)}"><div class="label"><span class="name">${escapeHtml(status.replaceAll('_',' '))}</span><strong>${count}</strong></div><div class="track"><div class="bar" style="width:${count/max*100}%"></div></div></div>`).join('');
}
async function refresh(){
  const key=document.querySelector('#api-key').value.trim();
  const headers=key?{'X-Mavuno-Api-Key':key}:{};
  const message=document.querySelector('#message');
  try{
    const response=await fetch('/mavuno/status/summary',{headers});
    if(!response.ok)throw new Error(response.status===401?'Enter a valid API key to view status data.':`Status request failed (${response.status}).`);
    const data=await response.json();
    document.querySelector('#dashboard').innerHTML=Object.keys(titles).map(key=>`<section><div class="section-head"><h2>${titles[key]}</h2><span class="total">${data[key].total}</span></div>${rows(data[key],key)}</section>`).join('');
    document.querySelector('#updated').textContent=`Updated ${new Date(data.generated_at).toLocaleString()}`;
    message.textContent='';
  }catch(error){ message.textContent=error.message; }
}
document.querySelector('#auth-form').addEventListener('submit',event=>{event.preventDefault();refresh();});
refresh(); setInterval(refresh,30000);
</script>
</body>
</html>"""
