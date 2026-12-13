/**
 * 数字生态空间的动态背景
 * ---------------------------------------------------------------
 * 移植自 02-ecology 的森林粒子场：底图铺成 WebGL 纹理，再按纹理亮度采点
 * （约 30 万个），每颗粒子用各自噪声缓慢游走 + 明暗呼吸，叶幕看起来是活的。
 * 与原版一致：镜头固定（No camera or field sway），纵深运动交给飞行层。
 * 纯静态托管可用，不依赖任何后端。
 */
const BG_VS = `attribute vec2 aPosition;varying vec2 vUv;
void main(){vUv=vec2((aPosition.x+1.)*.5,(1.-aPosition.y)*.5);gl_Position=vec4(aPosition,0.,1.);}`;

const SHARED = `precision highp float;
uniform float uTime;uniform vec2 uSize;
float mask(vec2 p){return smoothstep(.02,.06,p.x)*(1.-smoothstep(.94,.98,p.x))*smoothstep(.02,.06,p.y)*(1.-smoothstep(.94,.98,p.y));}
float hash(float n){return fract(sin(n*12.9898+78.233)*43758.5453);}
float noise(float t,float seed){float k=floor(t);float f=fract(t);f=f*f*(3.-2.*f);return mix(hash(k+seed),hash(k+1.+seed),f);}
`;

const BG_FS = SHARED + `uniform sampler2D uImage;varying vec2 vUv;
void main(){vec3 c=texture2D(uImage,vUv).rgb;gl_FragColor=vec4(c*(1.-.34*mask(vUv)),1.);}`;

const POINT_VS = SHARED + `
attribute vec2 aUv;attribute vec3 aColor;attribute float aSeed;
uniform float uPixelScale;uniform float uHalo;
varying vec3 vColor;varying float vAlpha;
void main(){
  float s=aSeed*3200.;
  float speed=.55+hash(s+6.)*1.05;
  float t=uTime*speed+hash(s+7.)*80.;
  // 每个坐标各自游走，不共用一条正弦方向
  vec2 wander=vec2(noise(t,s+13.),noise(t*.83,s+819.))*2.-1.;
  vec2 detail=vec2(noise(t*2.13,s+411.),noise(t*1.71,s+1219.))*2.-1.;
  float radius=2.5+hash(s+89.)*7.;
  vec2 uv=aUv+(wander*radius+detail*1.15)*mask(aUv)/uSize;
  // 亮暗各自缓慢呼吸，只有少数会同时亮起来；颜色仍取自底图
  float light=noise(uTime*(.8+hash(s+52.)*1.1)+hash(s+5.)*60.,s+2521.);
  float glint=pow(smoothstep(.30,.96,light),2.4);
  float luma=dot(aColor,vec3(.2126,.7152,.0722));
  float depth=.4+.6*hash(s+104.);
  float core=(1.1+depth*1.8)*(1.+glint*.22);
  gl_PointSize=max(1.,mix(core,core*3.7,uHalo)*uPixelScale);
  gl_Position=vec4(uv.x*2.-1.,1.-uv.y*2.,0.,1.);
  vColor=aColor*(1.25+glint*2.8);
  vAlpha=mix(.30+glint*.6,glint*.12,uHalo)*mask(uv)*smoothstep(.025,.09,luma);
}`;

const POINT_FS = `precision highp float;uniform float uHalo;varying vec3 vColor;varying float vAlpha;
void main(){float r=length(gl_PointCoord-.5)*2.;float core=1.-smoothstep(.15,1.,r);
  float halo=exp(-r*r*5.)*(1.-smoothstep(.65,1.,r));
  gl_FragColor=vec4(vColor,vAlpha*mix(core,halo,uHalo));}`;

function compile(gl, type, source) {
  const sh = gl.createShader(type);
  gl.shaderSource(sh, source);
  gl.compileShader(sh);
  if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(sh));
  return sh;
}

function link(gl, vs, fs) {
  const p = gl.createProgram();
  gl.attachShader(p, compile(gl, gl.VERTEX_SHADER, vs));
  gl.attachShader(p, compile(gl, gl.FRAGMENT_SHADER, fs));
  gl.linkProgram(p);
  if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p));
  return p;
}

export class EcologyBackground {
  constructor(canvas, url) {
    this.canvas = canvas;
    this.url = url;
    this.time = 0;
    this.paused = false;
    this.ready = false;
    this._raf = 0;
    this._prev = 0;
    this._reduced = matchMedia('(prefers-reduced-motion: reduce)');
    this._onResize = () => this._resize();
    this._onVisibility = () => { this._prev = 0; };
    this._img = new Image();
    this._img.decoding = 'async';
    this._img.src = url;
    this._init();
  }

  async _init() {
    try {
      await this._img.decode();
      const gl = this.canvas.getContext('webgl', {
        alpha: false, antialias: false, depth: false, premultipliedAlpha: false
      });
      if (!gl) throw new Error('WebGL unavailable');
      this.gl = gl;

      this.bg = link(gl, BG_VS, BG_FS);
      this.points = link(gl, POINT_VS, POINT_FS);

      this.quad = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, this.quad);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);

      this.texture = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, this.texture);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, this._img);

      this._buildPoints();

      this.ready = true;
      this._resize();
      if (this._reduced.matches) { this.paused = true; this._render(); }
      else this._raf = requestAnimationFrame((t) => this._tick(t));

      addEventListener('resize', this._onResize);
      document.addEventListener('visibilitychange', this._onVisibility);
      this._reduced.addEventListener('change', (e) => {
        this.paused = e.matches;
        this._prev = 0;
        if (this.paused) this._render();
      });
      this.canvas.addEventListener('webglcontextlost', (e) => { e.preventDefault(); this.ready = false; });
    } catch (e) {
      console.warn('[ecology-bg] dynamic background failed, falling back to static plate:', e);
      this.ready = false;
    }
  }

  /** 按底图亮度采点：暗处不要，随机丢掉一成，点密度跟着叶幕走 */
  _buildPoints() {
    const img = this._img;
    const w = img.naturalWidth;
    const h = img.naturalHeight;
    const sample = document.createElement('canvas');
    sample.width = w;
    sample.height = h;
    const ctx = sample.getContext('2d', { willReadFrequently: true });
    ctx.drawImage(img, 0, 0);
    const pixels = ctx.getImageData(0, 0, w, h).data;

    let seed = 191919;
    const random = () => { seed = (1664525 * seed + 1013904223) >>> 0; return seed / 4294967296; };

    const verts = [];
    for (let y = 0; y < h; y += 2) {
      for (let x = 0; x < w; x += 2) {
        const px = x + ((random() * 2) | 0);
        const py = y + ((random() * 2) | 0);
        if (px >= w || py >= h) continue;
        const i = (py * w + px) * 4;
        const r = pixels[i] / 255, g = pixels[i + 1] / 255, b = pixels[i + 2] / 255;
        const l = r * 0.2126 + g * 0.7152 + b * 0.0722;
        if (l < 0.035 || random() > 0.9) continue;
        verts.push((px + 0.5) / w, (py + 0.5) / h, r, g, b, random());
      }
    }

    this.count = verts.length / 6;
    const gl = this.gl;
    this.buffer = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, this.buffer);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(verts), gl.STATIC_DRAW);
    this.stride = 6 * 4;
  }

  _resize() {
    if (!this.ready) return;
    const dpr = Math.min(devicePixelRatio || 1, 2);
    const w = Math.max(1, Math.round(this.canvas.clientWidth * dpr));
    const h = Math.max(1, Math.round(this.canvas.clientHeight * dpr));
    if (this.canvas.width !== w || this.canvas.height !== h) {
      this.canvas.width = w;
      this.canvas.height = h;
    }
    // 覆盖式铺满：等比放大到底图铺满画布，超出部分裁掉（等价 object-fit: cover）
    const scale = Math.max(w / this._img.naturalWidth, h / this._img.naturalHeight);
    const cw = this._img.naturalWidth * scale;
    const ch = this._img.naturalHeight * scale;
    this._view = {
      x: Math.round((w - cw) / 2), y: Math.round((h - ch) / 2),
      w: Math.round(cw), h: Math.round(ch), cw: w, ch: h
    };
    this._render();
  }

  _tick(now) {
    this._raf = requestAnimationFrame((t) => this._tick(t));
    if (!this.ready) return;
    const delta = this._prev ? Math.min(0.06, (now - this._prev) / 1000) : 0;
    this._prev = now;
    if (this.paused || document.hidden) return;
    this.time += delta;
    this._render();
  }

  _render() {
    if (!this.ready) return;
    const gl = this.gl;
    const v = this._view;
    gl.viewport(0, 0, v.cw, v.ch);
    gl.clearColor(0.028, 0.043, 0.039, 1);
    gl.clear(gl.COLOR_BUFFER_BIT);
    gl.viewport(v.x, v.y, v.w, v.h);

    // 底图
    gl.disable(gl.BLEND);
    gl.useProgram(this.bg);
    gl.uniform1f(gl.getUniformLocation(this.bg, 'uTime'), this.time);
    gl.uniform2f(gl.getUniformLocation(this.bg, 'uSize'), this._img.naturalWidth, this._img.naturalHeight);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.quad);
    const a = gl.getAttribLocation(this.bg, 'aPosition');
    gl.enableVertexAttribArray(a);
    gl.vertexAttribPointer(a, 2, gl.FLOAT, false, 0, 0);
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, this.texture);
    gl.uniform1i(gl.getUniformLocation(this.bg, 'uImage'), 0);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    gl.disableVertexAttribArray(a);

    // 粒子：先一层柔光，再一层实心
    gl.useProgram(this.points);
    gl.uniform1f(gl.getUniformLocation(this.points, 'uTime'), this.time);
    gl.uniform2f(gl.getUniformLocation(this.points, 'uSize'), this._img.naturalWidth, this._img.naturalHeight);
    gl.uniform1f(gl.getUniformLocation(this.points, 'uPixelScale'), v.w / this._img.naturalWidth);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.buffer);
    const attrs = [['aUv', 2, 0], ['aColor', 3, 8], ['aSeed', 1, 20]];
    for (const [name, size, offset] of attrs) {
      const loc = gl.getAttribLocation(this.points, name);
      gl.enableVertexAttribArray(loc);
      gl.vertexAttribPointer(loc, size, gl.FLOAT, false, this.stride, offset);
    }
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.SRC_ALPHA, gl.ONE);
    const haloLoc = gl.getUniformLocation(this.points, 'uHalo');
    for (const halo of [1, 0]) {
      gl.uniform1f(haloLoc, halo);
      gl.drawArrays(gl.POINTS, 0, this.count);
    }
    for (const [name] of attrs) gl.disableVertexAttribArray(gl.getAttribLocation(this.points, name));
  }

  dispose() {
    cancelAnimationFrame(this._raf);
    removeEventListener('resize', this._onResize);
    document.removeEventListener('visibilitychange', this._onVisibility);
    const gl = this.gl;
    if (gl) {
      gl.deleteBuffer(this.quad);
      gl.deleteBuffer(this.buffer);
      gl.deleteTexture(this.texture);
      gl.deleteProgram(this.bg);
      gl.deleteProgram(this.points);
    }
    this.ready = false;
  }
}
