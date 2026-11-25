import * as THREE from 'three';

// A small abstract light cloud, separate from the scanned insect geometry.
export function createArrivalCloud(scene,pixelRatio){
 const count=2400,positions=new Float32Array(count*3),seeds=new Float32Array(count),offsets=new Float32Array(count*3),delays=new Float32Array(count);
 let seed=731;const random=()=>{seed=(Math.imul(seed,1664525)+1013904223)>>>0;return seed/4294967296};
 for(let i=0;i<count;i++){
  seeds[i]=random();delays[i]=i<1600?random()*.045:.05+random()*.25;
  const a=random()*Math.PI*2,z=random()*2-1,r=Math.pow(random(),.6),xy=Math.sqrt(1-z*z);
  offsets.set([Math.cos(a)*xy*r,z*r,Math.sin(a)*xy*r],i*3);
 }
 const curve=new THREE.CubicBezierCurve3(new THREE.Vector3(-3.5,1.85,1.1),new THREE.Vector3(-1.8,2.45,.7),new THREE.Vector3(.5,1.35,.5),new THREE.Vector3(0,.23,0));
 const geometry=new THREE.BufferGeometry();geometry.setAttribute('position',new THREE.BufferAttribute(positions,3).setUsage(THREE.DynamicDrawUsage));geometry.setAttribute('aSeed',new THREE.BufferAttribute(seeds,1));
 const uniforms={uTime:{value:0},uOpacity:{value:0},uPixel:{value:pixelRatio}};
 const material=new THREE.ShaderMaterial({transparent:true,depthWrite:false,blending:THREE.AdditiveBlending,uniforms,
  vertexShader:`attribute float aSeed;uniform float uTime;uniform float uPixel;varying float vSeed;varying float vTwinkle;void main(){vSeed=aSeed;vTwinkle=.6+.4*sin(uTime*(2.+aSeed*3.)+aSeed*91.);vec4 p=modelViewMatrix*vec4(position,1.);gl_Position=projectionMatrix*p;gl_PointSize=clamp((1.0+aSeed*1.5)*uPixel*16./-p.z,.8,4.5);}`,
  fragmentShader:`uniform float uOpacity;varying float vSeed;varying float vTwinkle;void main(){float r=length(gl_PointCoord-.5);if(r>.5)discard;vec3 color=mix(vec3(.37,.78,.56),vec3(.93,1.,.74),vSeed);gl_FragColor=vec4(color,(1.-smoothstep(.08,.5,r))*uOpacity*vTwinkle*.52);}`});
 const points=new THREE.Points(geometry,material);points.name='arrival-light-cloud';points.frustumCulled=false;scene.add(points);
 const canvas=document.createElement('canvas');canvas.width=canvas.height=128;const ctx=canvas.getContext('2d'),g=ctx.createRadialGradient(64,64,0,64,64,64);g.addColorStop(0,'rgba(220,255,191,.65)');g.addColorStop(.22,'rgba(148,239,181,.26)');g.addColorStop(.6,'rgba(83,190,145,.08)');g.addColorStop(1,'rgba(45,125,90,0)');ctx.fillStyle=g;ctx.fillRect(0,0,128,128);
 const halo=new THREE.Sprite(new THREE.SpriteMaterial({map:new THREE.CanvasTexture(canvas),transparent:true,depthWrite:false,blending:THREE.AdditiveBlending}));halo.name='arrival-halo';scene.add(halo);points.visible=halo.visible=false;
 const center=new THREE.Vector3();
 return {points,halo,count,update(state,time){
  const flight=state.mode==='arriving',closing=state.mode==='closing'||state.mode==='hold',scanning=state.mode==='scanning',reopening=state.mode==='reopening';
  const alpha=flight?THREE.MathUtils.smoothstep(state.phaseElapsed,0,.22):closing?1:reopening?1-THREE.MathUtils.smoothstep(state.phaseElapsed,0,.6):scanning?1-THREE.MathUtils.smoothstep(state.elapsed,0,.7):0;
  points.visible=halo.visible=alpha>.001;uniforms.uOpacity.value=alpha;uniforms.uTime.value=time;
  if(!points.visible)return;
  const progress=flight?Math.min(1,state.phaseElapsed/state.arrivalDuration):1;
  for(let i=0;i<count;i++){
   const t=THREE.MathUtils.clamp(progress*1.3-delays[i],0,1),j=i*3;curve.getPoint(t,center);
   const spread=.15*(1-t)+.085,swirl=Math.sin(t*Math.PI)*.09;
   positions[j]=center.x+offsets[j]*spread+Math.sin(time*2+seeds[i]*32)*swirl;
   positions[j+1]=center.y+offsets[j+1]*spread*.75;
   positions[j+2]=center.z+offsets[j+2]*spread+Math.cos(time*1.7+seeds[i]*37)*swirl;
  }
  geometry.attributes.position.needsUpdate=true;
  const head=Math.min(1,progress*1.3);curve.getPoint(head,halo.position);halo.scale.setScalar((.95-head*.3)*(1+Math.sin(time*3)*.05));halo.material.opacity=alpha;
 }};
}
