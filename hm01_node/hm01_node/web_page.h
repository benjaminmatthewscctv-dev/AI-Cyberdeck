// The management page. Everything is fetched from /status.json once a second; the forms POST and the page refreshes.
#pragma once

const char PAGE_HTML[] = R"HTML(<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>HM01 GPS node</title>
<style>
:root{--bg:#eef1f0;--card:#fff;--ink:#16201d;--mut:#5d6b67;--line:#d3dad7;--acc:#0f766e;--ok:#11734a;--bad:#b42318}
@media (prefers-color-scheme:dark){:root{--bg:#0f1413;--card:#182120;--ink:#e7eeeb;--mut:#9aa8a3;--line:#2d3a37;--acc:#5eead4;--ok:#6ee7a8;--bad:#fca5a5}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:860px;margin:0 auto;padding:16px;display:grid;gap:12px}
h1{font-size:1.2rem;margin:4px 0 0}h2{font-size:.8rem;text-transform:uppercase;letter-spacing:.06em;color:var(--mut);margin:0 0 8px}
.grid{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(250px,1fr))}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
dl{display:grid;grid-template-columns:auto 1fr;gap:3px 12px;margin:0}dt{color:var(--mut)}dd{margin:0;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.big{font:600 1.15rem ui-monospace,Consolas,monospace}.ok{color:var(--ok)}.bad{color:var(--bad)}
form{display:grid;gap:8px}label{display:grid;gap:2px;color:var(--mut);font-size:.85rem}
input{font:inherit;padding:6px 8px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--ink)}
.row{display:flex;flex-wrap:wrap;gap:8px}button{font:inherit;padding:7px 12px;border-radius:7px;border:1px solid var(--line);background:var(--bg);color:var(--ink);cursor:pointer}
button.pri{background:var(--acc);border-color:var(--acc);color:var(--card)}button.warn{color:var(--bad)}
pre{margin:0;white-space:pre-wrap;font:12px/1.4 ui-monospace,Consolas,monospace;color:var(--mut)}#msg{min-height:1.2em;color:var(--mut)}
</style></head><body><main>
<header><h1>HM01 GPS node</h1><div id="msg">connecting&hellip;</div></header>
<div class="grid">
<section class="card"><h2>GPS</h2><div class="big" id="pos">&ndash;</div><dl>
<dt>Fix</dt><dd id="fix"></dd><dt>Satellites</dt><dd id="sats"></dd><dt>Altitude</dt><dd id="alt"></dd><dt>HDOP</dt><dd id="hdop"></dd>
<dt>Speed</dt><dd id="spd"></dd><dt>UTC</dt><dd id="utc"></dd><dt>Rate</dt><dd id="rate"></dd><dt>Sentences</dt><dd id="sent"></dd></dl></section>
<section class="card"><h2>WiFi</h2><dl><dt>Network</dt><dd id="ssid"></dd><dt>Address</dt><dd id="ip"></dd><dt>Signal</dt><dd id="rssi"></dd>
<dt>Uptime</dt><dd id="up"></dd><dt>Firmware</dt><dd id="fw"></dd></dl></section>
<section class="card"><h2>Cyberdeck</h2><dl><dt>Target</dt><dd id="deck"></dd><dt>Found by</dt><dd id="mode"></dd>
<dt>Deck heard</dt><dd id="heard"></dd><dt>Packets sent</dt><dd id="tx"></dd><dt>Token</dt><dd id="tok"></dd></dl></section>
</div>
<div class="grid">
<section class="card"><h2>Settings</h2><form id="set">
<label>Deck address (blank = find it automatically)<input name="host" id="f_host" maxlength="39" placeholder="auto"></label>
<label>Deck UDP port<input name="port" id="f_port" type="number" min="1" max="65535"></label>
<label>Send every (ms, 200&ndash;10000)<input name="send_ms" id="f_send" type="number" min="200" max="10000" step="100"></label>
<div class="row"><button class="pri" type="submit">Save</button></div></form></section>
<section class="card"><h2>GPS controls</h2><div class="row">
<button data-post="/gps/rate?hz=1">1 Hz</button><button data-post="/gps/rate?hz=5">5 Hz</button><button data-post="/gps/setup">Re-run GPS setup</button></div>
<h2 style="margin-top:12px">Last setup</h2><pre id="log"></pre></section>
<section class="card"><h2>Device</h2><div class="row"><button class="warn" data-post="/reboot" data-confirm="Reboot the node?">Reboot</button></div></section>
</div></main>
<script>
const $=id=>document.getElementById(id),msg=t=>$('msg').textContent=t;let filled=false;
function age(ms){if(ms<0)return'never';const s=Math.round(ms/1000);return s<60?s+' s ago':Math.round(s/60)+' min ago'}
function dur(s){const h=Math.floor(s/3600),m=Math.floor(s%3600/60);return(h?h+' h ':'')+m+' min '+(s%60)+' s'}
async function tick(){try{const r=await fetch('/status.json',{cache:'no-store'});const d=await r.json(),g=d.gps,w=d.wifi,k=d.deck;
$('pos').textContent=g.fix>0?g.lat.toFixed(6)+', '+g.lon.toFixed(6):'no fix yet';
$('fix').innerHTML=g.fix>0?'<span class=ok>'+(g.fix==2?'DGPS/SBAS':'GPS')+'</span>':'<span class=bad>none</span>';
$('sats').textContent=g.sats+' used / '+g.inview+' in view';$('alt').textContent=g.fix>0?g.alt.toFixed(1)+' m':'–';
$('hdop').textContent=g.fix>0?g.hdop.toFixed(1):'–';$('spd').textContent=(g.knots*1.852).toFixed(1)+' km/h, '+g.course.toFixed(0)+'°';
$('utc').textContent=(g.date||'')+' '+(g.utc||'–');$('rate').textContent=g.hz.toFixed(1)+' Hz (set '+g.hz_set+' Hz, '+g.baud+' baud)';
$('sent').textContent=g.ok+' ok, '+g.bad+' bad, last '+age(g.last_ms);
$('ssid').textContent=w.ssid||'–';$('ip').textContent=w.ip;$('rssi').textContent=w.rssi+' dBm';$('up').textContent=dur(d.up);$('fw').textContent=d.fw;
$('deck').textContent=k.ip?k.ip+':'+k.port:'not found yet';$('mode').textContent={fixed:'fixed address',cyberdeck:'cyberdeck on the Pi (answered DECKGPS?)',deckd:'deckd broadcast (UDP 47800)'}[k.via]||'searching';
$('heard').textContent=age(k.heard_ms);$('tx').textContent=k.sent+(k.err?' ('+k.err+' failed)':'');
$('tok').innerHTML=k.token?'set':'<span class=bad>missing: DECK_TOKEN in arduino_secrets.h</span>';$('log').textContent=d.log;
if(!filled){$('f_host').value=k.host;$('f_port').value=k.port;$('f_send').value=d.send_ms;filled=true}
msg('live, updated '+new Date().toLocaleTimeString())}catch(e){msg('lost contact with the node, retrying')}}
async function post(u,b){msg('working…');try{const r=await fetch(u,{method:'POST',body:b,headers:{'Content-Type':'application/x-www-form-urlencoded'}});msg(await r.text())}catch(e){msg('request failed')}filled=false;tick()}
$('set').addEventListener('submit',e=>{e.preventDefault();post('/settings',new URLSearchParams(new FormData(e.target)).toString())});
document.querySelectorAll('[data-post]').forEach(b=>b.addEventListener('click',()=>{if(b.dataset.confirm&&!confirm(b.dataset.confirm))return;post(b.dataset.post,'')}));
tick();setInterval(tick,1000);
</script></body></html>
)HTML";
