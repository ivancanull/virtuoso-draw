// Draft guidance stays local until Confirm; stored points use the editor's design coordinates.
window.SketchCanvas = function ({host, toPoint, save, onClose}) {
  if (host.querySelector('.sketch-overlay')) return;
  const previousFocus = document.activeElement;
  const root = document.createElement('div'); root.className = 'sketch-overlay';
  root.setAttribute('role','dialog'); root.setAttribute('aria-label','Sketch guidance'); root.setAttribute('aria-modal','true');
  root.innerHTML = `<svg class="sketch-sheet" aria-label="Draw guidance here"></svg>
    <div class="sketch-controls"><strong>Sketch guidance</strong><span>Draw over the design, then confirm.</span>
    <textarea aria-label="Sketch instruction" placeholder="Describe what the AI should change…" rows="2"></textarea>
    <div class="sketch-actions"><button data-action="undo">Undo stroke</button><button data-action="clear">Clear</button>
    <span class="sketch-message" role="status"></span><button data-action="cancel">Cancel</button><button data-action="confirm">Confirm sketch</button></div></div>`;
  host.append(root);
  const sheet = root.querySelector('svg'), input = root.querySelector('textarea'), message = root.querySelector('.sketch-message');
  const button = name => root.querySelector(`[data-action="${name}"]`);
  let strokes = [], active = null, busy = false;
  function update() {
    button('confirm').disabled = busy || !!active || !strokes.length || !input.value.trim();
    button('undo').disabled = busy || !strokes.length;
    button('clear').disabled = busy || !strokes.length;
    button('cancel').disabled = busy; input.disabled = busy;
  }
  function point(event) {
    const r = sheet.getBoundingClientRect();
    return {screen:[event.clientX-r.left,event.clientY-r.top], world:toPoint(event).map(v=>+v.toFixed(6))};
  }
  function paint(stroke) { stroke.node.setAttribute('points',stroke.points.map(p=>p.screen.join(',')).join(' ')); }
  sheet.addEventListener('pointerdown',e=>{
    if (busy || active || e.button !== 0) return;
    e.preventDefault(); sheet.setPointerCapture(e.pointerId);
    const node = document.createElementNS('http://www.w3.org/2000/svg','polyline'); sheet.append(node);
    active={node,points:[point(e)],pointer:e.pointerId}; paint(active); update();
  });
  sheet.addEventListener('pointermove',e=>{
    if (!active || active.pointer !== e.pointerId) return;
    active.points.push(point(e)); paint(active);
  });
  sheet.addEventListener('pointerup',e=>{
    if (!active || active.pointer !== e.pointerId) return;
    active.points.push(point(e)); paint(active);
    if (active.points.some(p=>Math.hypot(p.screen[0]-active.points[0].screen[0],p.screen[1]-active.points[0].screen[1])>2)) strokes.push(active);
    else active.node.remove();
    active=null; update();
  });
  sheet.addEventListener('pointercancel',()=>{ if(active) active.node.remove(); active=null; update(); });
  function undo() { if (!busy && strokes.length) strokes.pop().node.remove(); update(); }
  button('undo').onclick=undo;
  button('clear').onclick=()=>{for(const s of strokes)s.node.remove();strokes=[];update();};
  function close(saved=false) {
    if(busy)return;
    window.removeEventListener('keydown',keys,true);root.remove();previousFocus?.focus();onClose?.(saved);
  }
  button('cancel').onclick=()=>close();
  button('confirm').onclick=async()=>{
    if(button('confirm').disabled)return;
    busy=true;message.textContent='Saving…';update();
    try {
      await save({text:input.value.trim(),strokes:strokes.map(s=>s.points.map(p=>p.world))});
      busy=false;close(true);
    } catch(error) {busy=false;message.textContent=`Could not save: ${error.message}`;update();}
  };
  input.addEventListener('input',update);
  function keys(e) {
    e.stopImmediatePropagation();
    if(e.key==='Escape'){e.preventDefault();close();}
    else if(e.target!==input && (e.ctrlKey||e.metaKey) && e.key.toLowerCase()==='z'){e.preventDefault();undo();}
    else if(e.key==='Tab') {
      const controls=[...root.querySelectorAll('textarea,button')].filter(n=>!n.disabled);
      if(e.shiftKey && document.activeElement===controls[0]){e.preventDefault();controls.at(-1).focus();}
      else if(!e.shiftKey && document.activeElement===controls.at(-1)){e.preventDefault();controls[0].focus();}
    }
  }
  window.addEventListener('keydown',keys,true);
  update();input.focus();
};
