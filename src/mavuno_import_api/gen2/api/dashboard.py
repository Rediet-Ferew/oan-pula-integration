"""A status page. The page itself holds no data; it asks for the key and reads /summary."""
PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Pula import status</title>
<style>
body{margin:0;background:#f5f7f4;color:#16251f;font:15px/1.45 system-ui,sans-serif}
main{width:min(900px,calc(100% - 32px));margin:40px auto}
input,button{border:1px solid #dfe6e1;border-radius:8px;padding:9px 11px;font:inherit}
button{background:#173f31;color:#fff;cursor:pointer}
section{background:#fff;border:1px solid #dfe6e1;border-radius:12px;padding:18px;margin-top:16px}
td{padding:4px 18px 4px 0}#message{color:#a23a2a;min-height:22px}
</style></head><body><main><h1>Pula import status</h1>
<form id="f"><input id="k" type="password" placeholder="API key" autocomplete="off">
<button>Load</button></form>
<p id="message"></p><div id="out"></div></main>
<script>
const table=(title,group)=>{const s=document.createElement('section');const h=document.createElement('h2');
h.textContent=`${title}: ${group.total}`;s.append(h);const t=document.createElement('table');
for(const [k,v] of Object.entries(group.counts).sort()){const r=t.insertRow();r.insertCell().textContent=k;
r.insertCell().textContent=v}s.append(t);return s};
document.getElementById('f').onsubmit=async e=>{e.preventDefault();const m=document.getElementById('message');
m.textContent='';const r=await fetch('/mavuno/imports/summary',{headers:{'X-Mavuno-Api-Key':
document.getElementById('k').value}});if(!r.ok){m.textContent='Could not load: '+r.status;return}
const d=await r.json();document.getElementById('out').replaceChildren(table('Records',d.imports),
table('Registry messages',d.submissions))};
</script></body></html>"""
