/* Procedural light points, aligned to the existing 1024 × 1536 raster.
   Positions share the image's exact screen transform; the source image is unchanged. */
(() => {
 const canvas=document.querySelector('#particles'),ctx=canvas.getContext('2d'),image=document.querySelector('#device'),viewer=document.querySelector('#viewer');
 const phone=document.querySelector('.phone');let fontReady=false;document.fonts.ready.then(()=>{fontReady=true});
 const motion=matchMedia('(prefers-reduced-motion: reduce)');
 let seed=52739;function rand(){seed=(seed*1664525+1013904223)>>>0;return seed/4294967296}
 const shape=new Path2D('M141 375 Q187 333 234 289 Q290 303 337 287 L415 348 L415 402 L338 460 Q286 447 236 462 Q193 409 141 375 Z');
 const points=[];
 for(let side=0;side<2;side++)for(let i=0;i<9800;i++){
  let x,y;do{x=141+rand()*274;y=287+rand()*175}while(!ctx.isPointInPath(shape,x,y));
  if(side)x=1024-x;
  const angle=rand()*Math.PI*2,reach=210+rand()*460;
  points.push({x,y,sx:x+(side?1:-1)*reach*(.45+rand()*.55),sy:y+Math.sin(angle)*reach*.9,phase:rand()*Math.PI*2,delay:rand()*2.2,duration:2.2+rand()*1.5,size:.75+rand()*1.25,tint:Math.floor(rand()*3)});
 }
 let dpr=1,w=0,h=0,rect=null,started=null,elapsed=0,lastFrame=0,raf;
 const clamp=v=>Math.max(0,Math.min(1,v));
 const CYCLE=24,BRIGHTNESS=1.3;
 const stats={count:points.length,brightness:BRIGHTNESS,cycleDuration:CYCLE,cycle:0,phase:'waiting',elapsed:0,progress:0};window.lightboxParticles=stats;
 function geometry(){const r=viewer.getBoundingClientRect(),im=image.getBoundingClientRect();w=r.width;h=r.height;dpr=Math.min(devicePixelRatio||1,2);if(canvas.width!==Math.round(w*dpr)||canvas.height!==Math.round(h*dpr)){canvas.width=Math.round(w*dpr);canvas.height=Math.round(h*dpr)}rect={x:im.left-r.left,y:im.top-r.top,s:im.width/1024};}
 function halo(x,y,r,alpha){const g=ctx.createRadialGradient(x,y,0,x,y,r);g.addColorStop(0,`rgba(195,223,181,${alpha})`);g.addColorStop(.4,`rgba(164,206,173,${alpha*.5})`);g.addColorStop(1,'rgba(164,206,173,0)');ctx.fillStyle=g;ctx.fillRect(x-r,y-r,r*2,r*2)}
 function draw(now){raf=requestAnimationFrame(draw);if(!window.wireframePreview.state.ready||!fontReady)return;if(now-lastFrame<32)return;lastFrame=now;if(started===null){started=now;geometry();phone.classList.add('running')}elapsed=(now-started)/1000;const cycleTime=motion.matches?16:elapsed%CYCLE,t=cycleTime/2,dissolve=motion.matches?0:clamp((cycleTime-20)/3.2),fade=1-dissolve*dissolve*(3-2*dissolve);
 stats.elapsed=elapsed;stats.cycle=motion.matches?0:Math.floor(elapsed/CYCLE);stats.progress=clamp((t-.5)/5.9);stats.phase=cycleTime>=20?'dissolving':t<.5?'waiting':t<6.4?'gathering':'glowing';
 ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,w,h);if(!rect||!rect.s)return;ctx.translate(rect.x,rect.y);ctx.scale(rect.s,rect.s);ctx.globalCompositeOperation='screen';
 const glow=clamp((t-3)/3.4);for(const x of [282,742])halo(x,375,150,.065*BRIGHTNESS*fade*glow*(motion.matches?1:.94+.06*Math.sin(t*.7)));
 for(const p of points){const u=clamp((t-.5-p.delay)/p.duration);if(u<=0)continue;const smooth=1-Math.pow(1-u,3),wander=motion.matches?0:Math.sin(t*.9+p.phase);
 const x=dissolve*Math.cos(p.phase)*65+p.sx+(p.x-p.sx)*smooth+Math.sin(u*Math.PI)*Math.sin(p.phase+u*3)*50+(u===1?wander*.8:0),y=dissolve*Math.sin(p.phase)*48+p.sy+(p.y-p.sy)*smooth+Math.sin(u*Math.PI)*Math.cos(p.phase+u*2)*65+(u===1?Math.cos(t*.7+p.phase)*.65:0);
 const shimmer=motion.matches?.65:.55+.25*Math.sin(t*(.7+p.size*.4)+p.phase)+.2*Math.sin(t*2.1+p.phase*2),alpha=BRIGHTNESS*fade*Math.min(1,u*7)*(.25+shimmer*.43),size=p.size*(u<1?1.25:1);
 ctx.fillStyle=['#cce4c3','#eff0cd','#93bfa9'][p.tint];ctx.globalAlpha=alpha;ctx.fillRect(x,y,size,size);
 if(u<.94&&p.tint===0){ctx.globalAlpha=alpha*.14;ctx.beginPath();ctx.moveTo(x,y);ctx.lineTo(x+(p.sx-p.x)*(1-u)*.07,y+(p.sy-p.y)*(1-u)*.07);ctx.strokeStyle='#c3daba';ctx.lineWidth=.6;ctx.stroke()}
 if(p.size>1.96){ctx.globalAlpha=alpha*.11;ctx.fillRect(x-2,y-2,5,5)}
 }
 ctx.globalAlpha=1;ctx.globalCompositeOperation='source-over';
 }
 window.addEventListener('device-transform',geometry);new ResizeObserver(geometry).observe(viewer);document.addEventListener('visibilitychange',()=>{if(document.hidden){cancelAnimationFrame(raf);phone.classList.add('paused')}else{phone.classList.remove('paused');started=performance.now()-elapsed*1000;lastFrame=0;raf=requestAnimationFrame(draw)}});
 geometry();raf=requestAnimationFrame(draw);
})();
