// Generative woodland: sampled branching surfaces and a sparse terrain scan.
// This is a designed background, not measured ecological geometry.
export function createForest(canvas){
 // 设计稿是 393×852（手机竖屏）。画面按 cover 方式等比铺满实际画布，
 // 宽屏下不再把 393 宽的位图横向拉伸。
 const W=393,H=852,dpr=Math.min(devicePixelRatio,2);
 const layer=document.createElement('canvas');layer.width=W*dpr;layer.height=H*dpr;
 const ctx=canvas.getContext('2d');
 const g=layer.getContext('2d');g.scale(dpr,dpr);let seed=7126;
 const random=()=>{seed=(1664525*seed+1013904223)>>>0;return seed/4294967296};
 const palette={bark:[124,137,91],leaf:[89,133,90],mist:[61,129,137],warm:[156,115,65]};
 const warm=false,litEnabled=true;
 const lightColor=warm?[236,184,117]:[171,132,236];
 function dot(x,y,color,a=.6,size=.5){
  const reach=litEnabled?Math.exp(-Math.hypot(x-410,y+20)/540):0,lit=.22*reach;
  color=color.map((v,i)=>Math.min(255,v*(1+reach*.38)+lightColor[i]*lit));
  g.fillStyle=`rgba(${color.join(',')},${a})`;g.fillRect(x,y,size,size)}
 function branch(x,y,length,angle,width,level,color){
  const bend=(random()-.5)*length*.22,dx=Math.cos(angle)*length,dy=Math.sin(angle)*length;
  const point=t=>[x+dx*t+Math.sin(t*Math.PI)*bend,y+dy*t];
  const samples=Math.floor(length*width*2.4);
  for(let i=0;i<samples;i++){
   const t=random(),q=point(t),theta=random()*Math.PI*2,r=width*(1-t*.65)*Math.sin(theta);
   dot(q[0]-Math.sin(angle)*r,q[1]+Math.cos(angle)*r,color,(.24+random()*.61)*(.55+.45*Math.cos(theta)),.35+random()*.5);
  }
  // Occasional filaments avoid a solid or heavy wireframe outline.
  for(let strand=0;strand<3;strand++){
   g.beginPath();for(let i=0;i<=16;i++){const t=i/16,q=point(t),offset=(strand-1)*width*(1-.65*t);const px=q[0]-Math.sin(angle)*offset,py=q[1]+Math.cos(angle)*offset;i?g.lineTo(px,py):g.moveTo(px,py)}
   g.strokeStyle=`rgba(${color.join(',')},.2)`;g.lineWidth=.28;g.stroke();
  }
  if(level>0){const end=point(.94);branch(...end,length*(.58+random()*.14),angle+(random()-.5)*.42,width*.58,level-1,color);const fork=point(.53+random()*.28);branch(...fork,length*(.37+random()*.24),angle+(random()>.5?1:-1)*(.38+random()*.43),width*.4,level-1,color)}
  else {const q=point(1);if(q[1]>570)return;for(let i=0;i<250;i++){const a=random()*Math.PI*2,r=Math.sqrt(random())*(13+length*.38);dot(q[0]+Math.cos(a)*r*1.7,q[1]+Math.sin(a)*r*.42,palette.leaf,.14+random()*.32,.45)}}
 }
 // Distant trunks: green-cyan and smaller than the framing trees.
 for(let i=0;i<23;i++){const x=12+random()*370;branch(x,565+random()*80,115+random()*140,-Math.PI/2+(random()-.5)*.09,1.5+random()*2,3,palette.mist)}
 // Terrain bends towards a dark central clearing.
 for(let row=0;row<35;row++){
  const y=560+row*8;g.beginPath();
  for(let col=0;col<=65;col++){const x=col*6.1,z=Math.sin(x*.031+row*.13)*7+Math.sin(x*.067-row*.24)*3,yy=y+z*(.3+row*.045);col?g.lineTo(x,yy):g.moveTo(x,yy);
   for(let k=0;k<5;k++)dot(x+random()*5,yy+random()*6,row%5===0?palette.warm:palette.mist,.2+random()*.34,.35+random()*.4);
  }g.lineWidth=.25;g.strokeStyle=row%4===0?'rgba(127,146,84,.28)':'rgba(58,133,136,.17)';g.stroke();
 }
 // Tall near trees, with roots and branching canopies framing the specimen.
 for(const [x,y,l,a,w,c] of [[26,720,373,-1.57,10,palette.bark],[369,745,405,-1.63,13,palette.warm],[85,570,310,-1.64,5,palette.bark],[319,590,304,-1.51,6,palette.leaf],[-13,640,380,-1.35,12,palette.leaf]]){
  branch(x,y,l,a,w,4,c);
  for(let k=0;k<4;k++)branch(x,y,42+random()*70,(k%2?0:Math.PI)+(random()-.5)*.65,w*.35,1,c);
 }

 // Clustered leaf surfaces: overlapping crowns, not just bare branching lines.
 function foliage(cx,cy,rx,ry,count,tint){
  if(cy>555)return;
  for(let i=0;i<count;i++){
   const a=random()*Math.PI*2,r=Math.sqrt(random()),x=cx+Math.cos(a)*r*rx,y=cy+Math.sin(a)*r*ry;
   const lobes=.72+.28*Math.sin(a*5+cx);if(r>lobes)continue;
   dot(x,y,tint,.23+random()*.53,.35+random()*.55);
  }
  for(let k=0;k<3;k++){
   g.beginPath();for(let i=0;i<21;i++){const a=i/20*Math.PI*2,r=.72+.15*Math.sin(a*5+cx),x=cx+Math.cos(a)*rx*r,y=cy+Math.sin(a)*ry*r;i?g.lineTo(x,y):g.moveTo(x,y)}
   g.strokeStyle=`rgba(${tint.join(',')},.12)`;g.lineWidth=.23;g.stroke();
  }
 }
 // High canopy forms an irregular arch; the upper-right opening admits light.
 for(let i=0;i<130;i++){
  const x=random()*430-20,y=45+random()*205;
  if(x>300&&y<105)continue;
  foliage(x,y,14+random()*34,7+random()*17,350,i%4===0?palette.mist:palette.leaf);
 }
 // Mid-level bushes and low crowns on both sides of the central clearing.
 for(let i=0;i<105;i++){
  const side=i%2,x=side?312+random()*95:random()*82-10,y=240+random()*470;
  foliage(x,y,13+random()*25,7+random()*15,270,i%5===0?palette.warm:palette.leaf);
 }
 // Lower clearing intentionally contains only trunks, roots and terrain scan lines.
 // Airborne scanner returns and sparse canopy strands.
 for(let i=0;i<3500;i++){let x=random()*W,y=random()*H;dot(x,y,palette.mist,.05+random()*.15,.4)}
 // Reduce interference in the central wing area without creating a hard mask.
 g.globalCompositeOperation='destination-out';const fade=g.createRadialGradient(197,390,28,197,390,210);fade.addColorStop(0,'rgba(0,0,0,.48)');fade.addColorStop(1,'rgba(0,0,0,0)');g.fillStyle=fade;g.fillRect(0,0,W,H);g.globalCompositeOperation='source-over';

 // Screen-space volumetric light: one off-screen source, broad angular falloff,
 // softer secondary rays and partial canopy occlusion; no hard cone boundary.
 const light=document.querySelector('#place-light');light.width=W;light.height=H;
 const lc=light.getContext('2d'),im=lc.createImageData(W,H),rgba=im.data;
 for(let y=0;y<H;y++)for(let x=0;x<W;x++){
  const dx=x-420,dy=y+34,d=Math.hypot(dx,dy),angle=Math.atan2(dx,dy);
  const main=Math.exp(-Math.pow((angle+.44)/.43,2));
  const rays=.70+.20*Math.exp(-Math.pow((angle+.20)/.065,2))+.19*Math.exp(-Math.pow((angle+.63)/.085,2));
  const occlusion=1-.34*Math.exp(-Math.pow((angle+.37)/.045,2))-.22*Math.exp(-Math.pow((angle+.77)/.045,2));
  const falloff=Math.exp(-d/470),haze=Math.exp(-d/400)*.035;
  const grain=.98+random()*.04;
  const alpha=litEnabled?(.44*main*rays*occlusion*falloff+haze)*grain*(warm?.86:1):0;
  const k=(y*W+x)*4;rgba[k]=lightColor[0];rgba[k+1]=lightColor[1];rgba[k+2]=lightColor[2];rgba[k+3]=Math.min(255,alpha*255);
 }
 lc.putImageData(im,0,0);
 let last=-1,vw=0,vh=0,k=1,ox=0,oy=0;
 function fit(){
  const w=Math.max(1,Math.round(canvas.clientWidth||W)),h=Math.max(1,Math.round(canvas.clientHeight||H));
  if(w===vw&&h===vh)return;
  vw=w;vh=h;
  canvas.width=Math.round(w*dpr);canvas.height=Math.round(h*dpr);
  k=Math.max(w/W,h/H);
  ox=(w-W*k)/2;oy=(h-H*k)/2;
}
return {draw(time){
  if(time-last<.08&&last>=0)return;last=time;
  fit();
  ctx.setTransform(1,0,0,1,0,0);ctx.clearRect(0,0,canvas.width,canvas.height);
  ctx.setTransform(dpr*k,0,0,dpr*k,ox*dpr,oy*dpr);ctx.globalAlpha=.96;
  ctx.drawImage(layer,0,0,layer.width,layer.height,Math.sin(time*.08)*1.4-2,Math.cos(time*.06)*1.1-2,W+4,H+4);
 }};
}
