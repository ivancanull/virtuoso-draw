const grid = document.querySelector('#designs'), status = document.querySelector('#status');
const search = document.querySelector('#search'), kind = document.querySelector('#kind');
let designs = [], loading = false;
const NS = 'http://www.w3.org/2000/svg';
function preview(card, type) {
  const svg = document.createElementNS(NS, 'svg');
  svg.setAttribute('aria-label', type + ' preview');
  if (!card.bbox) return svg;
  const [[x0,y0],[x1,y1]] = card.bbox, w = Math.max(x1-x0,1), h = Math.max(y1-y0,1), pad = Math.max(w,h)*.08;
  svg.setAttribute('viewBox', `${x0-pad} ${-y1-pad} ${w+2*pad} ${h+2*pad}`);
  function rect(x,y,X,Y,color) {
    const r = document.createElementNS(NS,'rect');
    for (const [k,v] of Object.entries({x,y:-Y,width:X-x,height:Y-y,fill:'none',stroke:color,'stroke-width':1,'vector-effect':'non-scaling-stroke'})) r.setAttribute(k,v);
    svg.append(r);
  }
  if (type === 'schematic') {
    for (const b of card.boxes || []) rect(...b,'#59d994');
    for (const points of card.paths || []) {
      const p = document.createElementNS(NS,'polyline');
      p.setAttribute('points',points.map(([x,y])=>`${x},${-y}`).join(' '));
      p.setAttribute('fill','none'); p.setAttribute('stroke','#70aaff');
      p.setAttribute('stroke-width','1'); p.setAttribute('vector-effect','non-scaling-stroke'); svg.append(p);
    }
  } else {
    const colors = ['#6fa9ff','#d6b76d','#ac89df','#63c2af'];
    const layers = Object.keys(card.layers || {});
    for (const [layer,x,y,X,Y] of card.shapes || []) rect(x,y,X,Y,colors[Math.max(0,layers.indexOf(layer))%colors.length]);
  }
  return svg;
}
function render() {
  const words = search.value.toLowerCase().trim().split(/\s+/).filter(Boolean);
  const shown = designs.filter(d => words.every(w => `${d.project || ""} ${d.name} ${d.view || ""} ${d.note || ""}`.toLowerCase().includes(w)) && (kind.value === 'all' || d[kind.value]));
  grid.replaceChildren();
  status.textContent = `${shown.length} of ${designs.length} designs`;
  if (!shown.length) status.textContent += ' — no matching designs.';
  for (const d of shown) {
    const article = document.createElement('article'); article.className='card';
    const previews = document.createElement('div'); previews.className='preview';
    const body = document.createElement('div'); body.className='body';
    const heading = document.createElement('h2'); heading.textContent=`${d.project ? d.project + " / " : ""}${d.name}`;
    const links = document.createElement('div'); links.className='views';
    for (const type of ['schematic','layout']) if (d[type]) {
      const slot = document.createElement('div'); slot.style.cssText='flex:1;min-width:0;display:grid;place-items:center';
      const button = document.createElement('button'); button.textContent = type + ' preview';
      button.onclick = async () => {
        button.disabled = true; button.textContent = 'Loading preview…';
        try {
          const response = await fetch(`/api/design-preview?design=${encodeURIComponent(d.name)}&view=${type}${d.project_id ? "&project=" + d.project_id : ""}`, {signal:AbortSignal.timeout(15000)});
          if (!response.ok) throw new Error(`HTTP ${response.status}`);
          slot.replaceChildren(preview(await response.json(),type));
        } catch (error) { button.textContent='Retry preview'; button.title=error.message; button.disabled=false; }
      };
      slot.append(button); previews.append(slot);
      const a = document.createElement('a'); a.textContent=type === 'layout' ? 'Layout' : 'Schematic';
      a.href=`${type === 'layout' ? '/layout.html' : '/index.html'}?design=${encodeURIComponent(d.name)}${d.project_id ? "&project=" + d.project_id : ""}`;
      a.setAttribute('aria-label',`Open ${d.name} ${type}`); links.append(a);
    }
    const detail = document.createElement('p');
    detail.textContent = [d.view, d.status, d.built_at ? 'Last build: ' + d.built_at : 'No build recorded', d.author ? 'By ' + d.author : '', d.note].filter(Boolean).join(' · ');
    body.append(heading,detail,links); article.append(previews,body); grid.append(article);
  }
}
async function load() {
  if (loading) return;
  loading = true;
  status.className=''; status.textContent='Loading designs…';
  document.querySelector('#refresh').disabled=true;
  try {
    let response = await fetch('/api/activity', {cache:'no-store', signal:AbortSignal.timeout(30000)});
    if (response.status === 404) response = await fetch('/api/catalog');
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    designs = (await response.json()).designs;
    render();
  } catch (error) {
    status.className='error';
    status.textContent=`Could not load designs: ${error.message}. Use Refresh to retry.`;
  }
  document.querySelector('#refresh').disabled=false;
  loading = false;
}
search.addEventListener('input',render); kind.addEventListener('change',render);
document.querySelector('#refresh').addEventListener('click',load); load();

setInterval(load, 2500);
