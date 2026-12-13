(() => {
 const viewer=document.querySelector('#viewer'),img=document.querySelector('#device'),loading=document.querySelector('#loading');
 const state={ready:false,scale:1,x:0,y:0,min:.65,max:4};let baseW=0,baseH=0,gesture=null,lastTap=null;
 const pointers=new Map();const clamp=(v,a,b)=>Math.max(a,Math.min(b,v));
 // 桌面横屏画面层转了 90°（css/app.css）：指针/盒子换算回线框自己的坐标系
 const ROT=matchMedia('(orientation: landscape) and (min-width: 900px)');
 const sPoint=e=>ROT.matches?{x:e.clientY,y:window.innerWidth-e.clientX}:{x:e.clientX,y:e.clientY};
 const sRect=el=>{const r=el.getBoundingClientRect();return ROT.matches?{left:r.top,top:window.innerWidth-r.right,width:r.height,height:r.width}:{left:r.left,top:r.top,width:r.width,height:r.height}};
 function center(){const r=sRect(viewer);return{x:r.left+r.width/2,y:r.top+r.height*.495}}
 function paint(){const r=sRect(viewer),mx=Math.max(0,(baseW*state.scale-r.width*.65)/2),my=Math.max(0,(baseH*state.scale-r.height*.55)/2);state.x=clamp(state.x,-mx,mx);state.y=clamp(state.y,-my,my);img.style.transform=`translate(-50%,-50%) translate(${state.x}px,${state.y}px) scale(${state.scale})`;window.dispatchEvent(new Event("device-transform"));}
 function reset(){state.scale=1;state.x=state.y=0;paint()}
 function resize(){if(!state.ready)return;const r=sRect(viewer),fit=Math.min(r.width*1.16/img.naturalWidth,r.height*.55/img.naturalHeight);baseW=img.naturalWidth*fit;baseH=img.naturalHeight*fit;img.style.width=baseW+'px';img.style.height=baseH+'px';paint()}
 function zoomAt(value,p){const c=center(),scale=clamp(value,state.min,state.max),ratio=scale/state.scale;state.x=p.x-c.x-(p.x-c.x-state.x)*ratio;state.y=p.y-c.y-(p.y-c.y-state.y)*ratio;state.scale=scale;paint()}
 function begin(){const pts=[...pointers.values()];if(!pts.length){gesture=null;viewer.classList.remove('dragging');return}const a=pts[0],b=pts[1];gesture={x:state.x,y:state.y,scale:state.scale,point:b?{x:(a.x+b.x)/2,y:(a.y+b.y)/2}:a,distance:b?Math.hypot(a.x-b.x,a.y-b.y):0};viewer.classList.add('dragging')}
 viewer.addEventListener('pointerdown',e=>{if(!state.ready||e.button!==0)return;e.preventDefault();viewer.focus({preventScroll:true});pointers.set(e.pointerId,sPoint(e));viewer.setPointerCapture(e.pointerId);begin()});
 viewer.addEventListener('pointermove',e=>{if(!pointers.has(e.pointerId)||!gesture)return;pointers.set(e.pointerId,sPoint(e));const pts=[...pointers.values()],a=pts[0],b=pts[1];if(b&&gesture.distance){const midpoint={x:(a.x+b.x)/2,y:(a.y+b.y)/2},c=center(),scale=clamp(gesture.scale*Math.hypot(a.x-b.x,a.y-b.y)/gesture.distance,state.min,state.max),ratio=scale/gesture.scale;state.x=midpoint.x-c.x-(gesture.point.x-c.x-gesture.x)*ratio;state.y=midpoint.y-c.y-(gesture.point.y-c.y-gesture.y)*ratio;state.scale=scale}else{state.x=gesture.x+a.x-gesture.point.x;state.y=gesture.y+a.y-gesture.point.y}paint()});
 function end(e){if(!pointers.has(e.pointerId))return;const p=sPoint(e);const tap=e.type==='pointerup'&&e.pointerType==='touch'&&pointers.size===1&&gesture&&!gesture.distance&&Math.hypot(p.x-gesture.point.x,p.y-gesture.point.y)<8;pointers.delete(e.pointerId);if(viewer.hasPointerCapture(e.pointerId))viewer.releasePointerCapture(e.pointerId);if(tap){const now=performance.now();if(lastTap&&now-lastTap.time<320&&Math.hypot(p.x-lastTap.x,p.y-lastTap.y)<25){reset();lastTap=null}else lastTap={time:now,x:p.x,y:p.y}}else lastTap=null;begin()}
 viewer.addEventListener('pointerup',end);viewer.addEventListener('pointercancel',end);viewer.addEventListener('lostpointercapture',end);
 viewer.addEventListener('wheel',e=>{if(!state.ready)return;e.preventDefault();const dy=e.deltaY*(e.deltaMode===1?16:e.deltaMode===2?viewer.clientHeight:1);zoomAt(state.scale*Math.exp(-clamp(dy,-500,500)*.002),sPoint(e))},{passive:false});
 viewer.addEventListener('dblclick',reset);viewer.addEventListener('keydown',e=>{if(['+','=','-','_','0','Home','ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(e.key)){e.preventDefault();if(['0','Home'].includes(e.key))reset();else if(['+','=','-','_'].includes(e.key))zoomAt(state.scale*(['+','='].includes(e.key)?1.2:1/1.2),center());else{state.x+=e.key==='ArrowLeft'?-24:e.key==='ArrowRight'?24:0;state.y+=e.key==='ArrowUp'?-24:e.key==='ArrowDown'?24:0;paint()}}});
 window.addEventListener('blur',()=>{pointers.clear();begin()});
 img.addEventListener('error',()=>{loading.hidden=false;loading.textContent='Failed to load the wireframe image. Please refresh and try again.'});
 img.decode().then(()=>{state.ready=true;resize();img.classList.add('ready');loading.hidden=true}).catch(()=>{loading.textContent='Failed to load the wireframe image. Please refresh and try again.'});
 new ResizeObserver(resize).observe(viewer);window.wireframePreview={state,reset};
})();
