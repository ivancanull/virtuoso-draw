// Read-only layout viewer smoke test; edit only a scratch fixture supplied by pytest.
import {spawn} from 'node:child_process';
import {mkdtempSync, readFileSync, writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
const [url, source, image] = process.argv.slice(2);
const port = 19000 + Math.floor(Math.random() * 10000);
const chrome = spawn('google-chrome', ['--headless=new','--disable-extensions','--disable-gpu','--no-first-run',
  `--remote-debugging-port=${port}`, `--user-data-dir=${mkdtempSync(join(tmpdir(),'vdraw-viewer-'))}`,
  '--window-size=1400,900','about:blank'], {stdio:'ignore'});
const sleep = ms => new Promise(resolve => setTimeout(resolve,ms));
let ws, seq=0; const pending=new Map();
function send(method, params={}) {
  const id=++seq; ws.send(JSON.stringify({id,method,params}));
  return new Promise((resolve,reject)=>pending.set(id,{resolve,reject}));
}
async function evaluate(expression) {
  const result=await send('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true});
  if (result.exceptionDetails) throw new Error(JSON.stringify(result.exceptionDetails));
  return result.result.value;
}
async function until(expression) {
  for(let i=0;i<100;i++) { if(await evaluate(expression)) return; await sleep(100); }
  console.error(await evaluate(`JSON.stringify({url:location.href,body:document.body?.innerText.slice(0,1200),check:document.querySelector('#check')?.textContent, drawn:document.querySelector('#board')?.dataset.drawn, snap: typeof snap !== 'undefined' ? snap : null})`));
  throw new Error('Timed out: '+expression);
}
try {
  let targets;
  for(let i=0;i<100;i++) {
    try { targets=await (await fetch(`http://127.0.0.1:${port}/json`)).json(); break; } catch { await sleep(100); }
  }
  if(!targets) throw new Error('Chrome did not start');
  ws=new WebSocket(targets.find(t=>t.type === 'page').webSocketDebuggerUrl);
  await new Promise(resolve=>ws.addEventListener('open',resolve,{once:true}));
  ws.addEventListener('message', event=>{
    const data=JSON.parse(event.data), call=pending.get(data.id);
    if (data.method === 'Runtime.exceptionThrown') console.error(JSON.stringify(data.params));
    if(call) { pending.delete(data.id); data.error ? call.reject(new Error(JSON.stringify(data.error))) : call.resolve(data.result); }
  });
  await send('Page.enable'); await send('Runtime.enable');
  await send('Page.navigate',{url});
  await until(`typeof snap !== 'undefined' && snap && document.querySelector('#board').dataset.drawn === '3'`);
  if(!(await evaluate(`Object.keys(colors).includes('metal1') && Object.keys(colors).includes('metal2') && colors.metal1 !== colors.metal2`))) throw new Error('layer colors missing');
  const data=JSON.parse(readFileSync(source,'utf8')); data.routing.rects[0].box[1][0]=25;
  writeFileSync(source,JSON.stringify(data));
  await until(`snap.layout.routing.rects[0].box[1][0] === 25`);
  // Legend toggles and fit operate on the existing canvas.
  await evaluate(`layerOn.metal1=false; draw(); fit();`);
  if(!(await evaluate(`layerOn.metal1 === false && Number.isFinite(view.scale)`))) throw new Error('layer toggle/fit failed');
  await evaluate(`layerOn.metal1=true; draw();`); await sleep(100);
  const capture=await send('Page.captureScreenshot',{format:'png'});
  writeFileSync(image,Buffer.from(capture.data,'base64'));
  await send('Page.navigate',{url:new URL('/',url).href});
  await until(`document.querySelectorAll('#designs .card').length > 0`);
  if(!(await evaluate(`Array.from(document.querySelectorAll('.views a')).some(a=>a.href.includes('project='))`))) throw new Error('project links missing');
  console.log('PASS layout rendering, distinct layers, fit/toggle, live refresh, activity home and scoped links');
} finally { if(ws) ws.close(); chrome.kill(); }
