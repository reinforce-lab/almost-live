// verify_timeshift.mjs: G1 gate. Drives viewer.html in a headless Chrome (muted) against a running zserve.
// usage: node verify_timeshift.mjs [url=http://127.0.0.1:8765/] [--pause 120] [--shot out.png] [--json out.json]
// Steps (DESIGN.md §4 G1): 1 start&latency, 2 pause/resume, 3 go-live, 4 highlight/transcript/seek accuracy,
//                          5 seek to t=0 plays, 6 /pos reaches the server.
import { spawn } from 'node:child_process';
import { mkdtempSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const argv = process.argv.slice(2);
const opt = (k, d) => { const i = argv.indexOf(k); return i >= 0 ? argv[i + 1] : d; };
const url = argv.find(a => a.startsWith('http')) || 'http://127.0.0.1:8765/';
const PAUSE = +opt('--pause', '120'), shot = opt('--shot'), jsonOut = opt('--json');
const port = 9334 + Math.floor(Math.random() * 200);
const prof = mkdtempSync(join(tmpdir(), 'vts-'));
const chrome = spawn('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', [
  '--headless=new', '--mute-audio', `--remote-debugging-port=${port}`, `--user-data-dir=${prof}`,
  '--autoplay-policy=no-user-gesture-required', '--window-size=1400,900', 'about:blank'], { stdio: 'ignore' });
const sleep = ms => new Promise(r => setTimeout(r, ms));
let ws, id = 0; const pend = new Map();
const send = (method, params = {}) => new Promise(r => { const i = ++id; pend.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
const ev = async expr => { const r = await send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true });
  if (r.result?.exceptionDetails) throw new Error(JSON.stringify(r.result.exceptionDetails).slice(0, 300)); return r.result?.result?.value; };
const S = `(()=>{const v=document.getElementById('v');const t=zts.pl2t(v.currentTime);const s=window.__sess;
  return {ct:+v.currentTime.toFixed(2),t:+t.toFixed(2),paused:v.paused,behind:+zts.behind().toFixed(1),edge:+zts.edgePL().toFixed(1),rs:v.readyState}})()`;
const steps = []; const rec = (name, ok, data) => { steps.push({ name, ok, ...data }); console.log((ok ? 'PASS ' : 'FAIL ') + name, JSON.stringify(data)); };
try {
  let target;
  for (let k = 0; k < 50 && !target; k++) { await sleep(200);
    try { target = (await (await fetch(`http://127.0.0.1:${port}/json`)).json()).find(t => t.type === 'page'); } catch {} }
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise(r => ws.onopen = r);
  ws.onmessage = m => { const d = JSON.parse(m.data); if (d.id && pend.has(d.id)) { pend.get(d.id)(d); pend.delete(d.id); } };
  await send('Page.enable');
  const tNav = Date.now();
  await send('Page.navigate', { url });
  // 1. starts within 10 s, behind live <= 30 s, end-to-end latency (wall clock of frame vs now)
  let st = null, started = null;
  for (let k = 0; k < 40; k++) { await sleep(500);
    try { st = await ev(S); } catch { continue; }
    if (st && st.ct > 0 && !st.paused && st.rs >= 3) { if (started === null) started = (Date.now() - tNav) / 1000; if ((Date.now() - tNav) > 6000) break; } }
  const sess = await ev(`fetch('timeline.json').then(r=>r.json()).then(x=>x.session)`);
  st = await ev(S);
  const e2e = sess ? +(Date.now() / 1000 - (sess.t0_wall_epoch + st.t)).toFixed(1) : null;
  rec('1 start+latency', started !== null && started <= 10 && st.behind <= 30 && e2e !== null && e2e <= 30, { start_s: started, behind_s: st.behind, end_to_end_latency_s: e2e, mode: await ev(`document.getElementById('mode').textContent`) });
  // 2. pause N s, resume continues from the paused position, behind grows by ~N
  await ev(`document.getElementById('v').pause(),1`); await sleep(500);
  const p0 = await ev(S); await sleep(PAUSE * 1000);
  const p1 = await ev(S);
  await ev(`document.getElementById('v').play().then(()=>1)`); await sleep(3000);
  const p2 = await ev(S);
  const grew = p1.behind - p0.behind;
  rec('2 pause/resume', Math.abs(p1.ct - p0.ct) < 0.5 && p2.ct > p1.ct && p2.ct - p1.ct < 5 && Math.abs(grew - PAUSE) < 10 && !p2.paused,
      { paused_at: p0.ct, after_pause: p1.ct, resumed_to: p2.ct, behind_before: p0.behind, behind_after: p1.behind, grew_s: +grew.toFixed(1), pause_s: PAUSE });
  // 3. go live: within 5 s behind <= 30
  const g0 = Date.now(); await ev(`zts.goLive(),1`);
  let g = null, gt = null;
  for (let k = 0; k < 20; k++) { await sleep(250); g = await ev(S); if (g.behind <= 30 && !g.paused && g.rs >= 3) { gt = (Date.now() - g0) / 1000; break; } }
  rec('3 go-live', gt !== null && gt <= 5, { took_s: gt, behind_s: g?.behind });
  // 4. clicks: highlight items, transcript lines, seekT accuracy (|t - target| <= 2)
  const clicks = await ev(`new Promise(async r=>{const out=[];const v=document.getElementById('v');
    const els=[...document.querySelectorAll('.hl')].slice(0,3).map(e=>['hl',e,+e.dataset.t-5]).concat([...document.querySelectorAll('.tr')].slice(0,2).map(e=>['tr',e,+e.dataset.t-1]));
    for(const [k,e,want] of els){e.click();await new Promise(z=>setTimeout(z,2500));out.push({k,want:+want.toFixed(2),got:+zts.pl2t(v.currentTime).toFixed(2)});}
    for(const want of [20, Math.max(0,zts.pl2t(zts.edgePL())-90)]){zts.seekT(want);await new Promise(z=>setTimeout(z,2500));out.push({k:'seekT',want:+want.toFixed(2),got:+zts.pl2t(v.currentTime).toFixed(2)});}
    r(out)})`);
  const bad = clicks.filter(c => Math.abs(c.got - c.want) > 2 + 2.6); // allow the 2.5 s of playback after the seek
  rec('4 jump accuracy', bad.length === 0 && clicks.filter(c => c.k !== 'seekT').length > 0, { clicks });
  // 5. seek to start, plays
  await ev(`zts.seekT(0),1`); await sleep(3000); const z = await ev(S);
  rec('5 seek to t=0 plays', z.t < 6 && z.t > 0.3 && !z.paused, { t: z.t });
  // 6. /pos arrived
  await sleep(5500);
  const pos = await ev(`fetch('state.json').then(r=>r.json()).then(s=>s.viewer_pos)`);
  rec('6 /pos', pos && Date.now() / 1000 - pos.at < 12, { pos });
  if (shot) { await ev(`zts.goLive(),1`); await sleep(3000); const s = await send('Page.captureScreenshot', { format: 'png' }); writeFileSync(shot, Buffer.from(s.result.data, 'base64')); }
} catch (e) { rec('exception', false, { error: String(e) }); }
finally {
  const ok = steps.length >= 6 && steps.every(s => s.ok);
  console.log('RESULT: ' + (ok ? 'PASS' : 'FAIL'));
  if (jsonOut) writeFileSync(jsonOut, JSON.stringify({ at: new Date().toISOString(), url, ok, steps }, null, 1));
  process.exitCode = ok ? 0 : 1;
  try { ws?.close(); } catch {} chrome.kill('SIGTERM'); await sleep(500); rmSync(prof, { recursive: true, force: true });
}
