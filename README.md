# 生命探索 · LIFE PROBE

把昆虫做成数字标本。工程拆成两个页面，靠一条静态数据线连接：

| 页面 | 入口 | 跑在哪 | 需要什么 |
| --- | --- | --- | --- |
| 生成端 | `index.html` | 本机 / 迷你主机 | `tools/bridge.py` + Python + 云端凭证 |
| 图谱端 | `gallery.html` | 任意静态托管 | 只有静态文件，没有后端 |

中间靠一次「发布」连接：生成完点发布 → `tools/publish.py` 把模型瘦身写进 `dist/gallery/` → 这个目录同步到服务器，公网页就多一只标本。图谱端只读，没有上传、没有登录、没有数据库。

生成端七屏：开始 → 入罩 → 拍照 → 三维重建 → 查看模型 → 命名 → 发布。

第四屏「重建」不是播动画，而是真的把照片交给 `insect-multiview-rig` 技能跑一遍：

```
三图筛选 → 去背抠图 → 单图生成 3D → 定位关节 → FK 蒙皮 → 绑定验证 → 点云导出
```

## 怎么跑

### 生成端（本机 / 迷你主机）

双击 `start.command`，它会拉起 `tools/bridge.py` 并打开浏览器。或者自己起：

```bash
python3 tools/bridge.py --port 8848 --mode live   # 真实生成；缺凭证直接报错退出
python3 tools/bridge.py --port 8848               # auto：有凭证就真实生成
LIFE_MODE=replay python3 tools/bridge.py --port 8848   # 强制回放演示
TOKENHUB_API_KEY=… python3 tools/bridge.py --port 8848                    # 真实生成
TENCENTCLOUD_SECRET_ID=… TENCENTCLOUD_SECRET_KEY=… python3 tools/bridge.py  # 同理
```

**必须走 `tools/bridge.py`**：第四屏要 POST 照片、收 SSE 日志，第七屏要调 `/api/publish`。纯静态服务器没有这些接口；直接双击 `index.html` 也不行，`file://` 下模块加载和 fetch 都会被拦。桥接默认只绑 `127.0.0.1`，不出本机。

首次准备一次运行环境（需要 3.11–3.13 与 numpy / Pillow / requests，纯 CPU，不需要 GPU 和 Blender）：

```bash
uv venv --python 3.12 .venv
uv pip install numpy pillow requests
```

迷你主机完全够用：流水线里最重的是 Pillow 抠图和 10 万点 numpy 采样，整机内存不到 1 GB；真正耗时的是等云端推理（进度条 26%→66% 那一段）。唯一要注意的是**睡眠会中断子进程**，做生成机就别合盖。

### 图谱端（公网）

生成端发布成功后点「打开图谱」，跳的是 `js/agent.js:31` 的 `GALLERY_URL`（默认指向已部署的公网地址）。本地 `/gallery.html` 只是离线预览，别人看不到，换服务器只要改那一行。

```bash
.venv/bin/python tools/publish.py --latest            # 发布最近一次生成
bash deploy/pack.sh --gallery /tmp/gallery.tar.gz     # 打纯静态包
tar -xzf /tmp/gallery.tar.gz -C /var/www/life-probe   # 解压即站点
```

`gallery.html` 自己会探测 `catalog.json` 的位置，所以开发时直接从项目根打开、部署时放在站点根，都能跑。

## 两种运行模式

| 模式 | 触发条件 | 行为 |
| --- | --- | --- |
| 真实生成 | 设了 `TENCENTCLOUD_SECRET_ID` / `TENCENTCLOUD_SECRET_KEY`（或 `TOKENHUB_API_KEY`） | 每次拍照都真的调混元 3D（腾讯云 API 直连），再本地去背、导出无骨骼 GLB |
| 真实生成（沿用 COS 密钥） | 只设了 `COS_SECRET_ID` / `COS_SECRET_KEY` | COS 与 ai3d 是同一套腾讯云密钥，缺 `TENCENTCLOUD_*` 时自动顶上 |
| 回放 | 什么凭证都没有，或显式 `LIFE_MODE=replay` | 回放 `assets/jobs/replay.json`（上一次真实运行的事件与产物）；采集屏仍是真实相机，但照片不上传、不落 `work/`，观察盒 / 生成 / 放飞全部用预制输入与产物 |

`start.command` 默认 `LIFE_MODE=live`：没有凭证会直接告诉你缺什么并退出，不会再悄悄进回放。
本机若开着 Clash 之类指向 `127.0.0.1:10808` 的系统代理但代理没启动，调云端前会自动直连并在子进程里设 `NO_PROXY`。

代理**活着**时也不让它揽腾讯云的活：`cloud_gen.ensure_network()`（`bridge.py` 启动时、`skill_pipeline.py` 直跑时各调一次）会把
`tencentcloudapi.com / tencentmaas.com / myqcloud.com / tencentcs.com` 合并进 `NO_PROXY`。所以
**生成时不用关梯子，看图时接着开**——提交、轮询、44 MB 的 GLB 下载全部直连，只有浏览器那侧还走代理。
梯子只在自己显式设了 `NO_PROXY=*` 时会整体直连，那个设置会被尊重、不会被覆盖。

回放不是造假：产物就是上一次真实跑出来的同一份 GLB / PLY，日志也是那次的事件流，界面上会明说「回放上次真实运行」。回放是开发用的预制测试路径——拍照照常是真的（照片只在本机取景，不上传、不落盘），但生成流水线、扫描盒里浮现的标本、放飞屏都用预制输入（`assets/mock/beetle_capture.png`）与预制产物（`assets/models/`），不写 `work/<job>/`，反复跑不会攒测试垃圾。凭证只从环境变量读，进子进程环境不落盘；服务器上用 `/etc/life-probe.env`（600 权限）。

抠图相关开关：

| 变量 | 默认 | 作用 |
| --- | --- | --- |
| `GEN_PROVIDER` | `auto` | 3D 生成通道：`auto` 先 TokenHub 再直连；`tencent` 只直连（吃 ai3d 资源包）；`tokenhub` 只网关 |
| `GEN_TIER` | `express` | `express` 走混元 3D 极速版 `hy-3d-express`（直连没有极速版接口）；`pro` 走 `hy-3d-3.1` 专业版 |
| `CUTOUT_MODE` | `auto` | `auto` 有 TokenHub Key 就生成式编辑，失败回退本地；`edit` 强制生成式（失败直接报错）；`local` 只用本地抠图 |
| `EDIT_PROVIDER` | `hy-image` | 抠图模型：`hy-image`（混元 3.5，0.15 元/张）、`minimax`（H3，约 0.15）、`hidream`（Edit，0.65） |
| `EDIT_MODEL` | 空 | 显式指定模型名，优先于 `EDIT_PROVIDER` |
| `EDIT_SIZE` | `1024x1024` | 编辑模型出图尺寸，越大越贵 |
| `EDIT_TIMEOUT` | `300` | 编辑接口超时（同步接口，通常 30–120 秒） |

图像编辑模型要先在 [TokenHub 在线推理](https://console.cloud.tencent.com/tokenhub/inference) 开启后付费或领取体验额度，否则返回 `402 / 401007`。

### 观察记录与物种识别

生成完点云后有一个 `identify` 阶段：把抠好的图交给视觉模型（默认 `deepseek-v4.1-flash-1017`；原 `hy-vision-2.0-instruct` 于 2026-12-30 下线），产出 `observation.json` 与 `observation.md`（就是你那份“观察编号…生态小知识”的版式）。识别结果按「原始帧 SHA-256 + 模型 + PROMPT_VERSION」缓存在 `work/_identify_cache/`，同图复跑不再调用模型。

- **环境数据不许模型编**：地点、坐标、天气、时间从 `work/<job>/observation_context.json` 读，模板见 `assets/observation_context.example.json`；模型只负责图里看得见的部分。
- **置信度门槛**：`< 0.55` 名称降级为“疑似”；不到物种级或 `< 0.7` 标记 `needs_review`，记录里写“需人工复核”。
- **动画参数**：`observation.json` 里的 `animation` 块由分类/形态/行为按规则推导（翅数/翅频、步频、触角类型、腹部呼吸），不依赖模型逐帧生成动作。
- 一次识别约 10 秒、按 token 计费（几分钱）；`IDENTIFY=0` 可关闭，已存在 `observation.json` 时自动跳过、不重复计费。
- **2D 几何布局是本地算的**：识别之后自动跑 `tools/autorig.py`，按抠图像素量出躯干、六条腿的 hip/knee/foot、触角与头尾（纯本地，约 0.5 秒，不调模型）。躯干字段模型优先、缺了用几何补；**腿反过来，几何有就整份用几何的**——模型给的是左右镜像的摆拍示意，长度普遍短两成，短腿会让远端粒子绑不上、画面上像粘住不走。整份缺失（置信 < 0.6、没 Key、识别失败、`IDENTIFY=0`）时整个布局都用几何的。落盘在 `work/<job>/inspection/display_layout.json`，`AUTORIG=0` 关闭。

## 一次生成实际发生了什么

`tools/skill_pipeline.py` 按固定顺序调用 `insect-multiview-rig/scripts/` 里的脚本：

1. **三图筛选** — X / Y / Z 三个机位选第一张可用的，写 `input_manifest.json`
2. **去背抠图** — 默认走生成式图像编辑：`tools/image_edit.py` 把选中图交给 TokenHub 的 `minimax-image-h3`（或 `hidream-image-o1-1.5-edit`），要求虫体居中、纯绿幕背景，再在本地按背景色反解软 alpha、去绿溢色，产出 1024² 透明底 PNG；`CUTOUT_MODE=local` 或没有 TokenHub Key 时回退 `prepare_images.py`（源图 alpha / mask / rembg）
3. **输入校验** — 批准 `prepared_manifest.json`，干跑 `prepare_manifest` 校验 alpha / 尺寸 / 传输预算
4. **单图生成 3D** — 混元 3D 3.1，Normal + PBR + 6 万面（`FACE_COUNT` 可改），下载后校验 GLB
5. **结构投影** — `inspect_model.py` 出六向正投影与包围盒

（绑骨骼 / FK 蒙皮 / 绑定验证 / 动画烘焙已废弃：目前只做 3D 模型 + 2.5D 粒子展示，交付无骨骼的静态 GLB。）

第 4 步换成自拍的真实照片也一样跑，只要照片够清晰、背景干净。

## 目录

```
index.html              生成端七屏结构
gallery.html            图谱端（纯静态只读）
css/app.css             全部样式
css/gallery.css         图谱端增量样式
js/app.js               生成端状态机 + 各屏交互（拍照取三轴图 → 提交工作流 → 发布）
js/agent.js             工作流对接层：POST /api/forge + SSE 事件 + POST /api/publish
js/gallery.js           图谱端主控：读清单 → 画生态空间 → 看档案与模型
js/catalog.js           图谱端数据层：探测 catalog.json、解析模型路径
js/specimen.js          模型查看（生成端与图谱端共用）
js/store.js             生成端本地草稿（localStorage）
tools/bridge.py         静态托管 + /api/forge + SSE + /api/publish
tools/publish.py        发布：瘦身 GLB → 写 dist/gallery/ → 登记 catalog.json
tools/skill_pipeline.py 技能流水线编排（5 个阶段）
tools/slim_glb.py       GLB 贴图降采样（publish 内部调用）
tools/autorig.py        按抠图像素做 2D 几何定位，产出 display_layout
tools/cloud_gen.py      图生 3D 提交 / 查询 / 下载（复用官方网关与校验）
tools/record_replay.py  把一次真实运行录成回放档
tools/make_assets.py    生成占位模型的脚本
insect-multiview-rig/   技能运行时脚本（prepare/generate/glb/inspect 四件）
assets/mock/            mock 拍摄照片（三轴原图）
assets/models/          占位模型 + 最近一次真实成品
assets/jobs/            回放档
dist/gallery/           发布产物：catalog.json + models/，拷到服务器就是公网页
work/                   真实生成的中间产物与交付物（回放不落盘）
```

## 接口

只在生成端（本机 bridge）存在，图谱端没有接口。

```
POST /api/forge
  { mock: true }                       用 assets/mock 的照片当三轴原图
  { frames: [{ axis:'X', dataUrl }] }  用真实拍到的三张图
← { job, mode: 'live' | 'replay', mock, frames, input }   // input 仅回放：预制照片路径

POST /api/publish
  { job?, name?, owner?, species?, latin? }   不传 job 则取最近一次已交付的任务
← { item, catalog, total, total_mb, images_mb, geo_mb }

GET  /api/jobs/<job>/events      SSE：stage / log / progress / artifact / done / error
GET  /api/jobs/<job>             断线重连用的状态快照
GET  /api/health                 { ready, mode, skill, input }   // 回放时前端用 input 代替实拍
GET  /work/<job>/deliver/…       本次交付的 GLB / PLY
```

`done` 事件里带 `info`：关节数、点云点数、选中轴、翼展/体长（模型单位）、附肢链数。界面上「FK 49 关节 · X 轴单图生成」就是这里来的。

## 换模型

不改代码，直接覆盖：

- `assets/models/insect.glb` — 占位模型，回放档不可用时的兜底
- `assets/models/beetle_rigged.glb` / `beetle_pointcloud.ply` — 回放档用的真实成品
- `assets/mock/beetle_capture.png` — 拍照 mock 图（建议用透明底或干净白底）

想重录回放档：跑完一次真实生成后

```bash
.venv/bin/python tools/record_replay.py --log work/<job>.log --work work/<job> --name beetle
```

## 生态空间的背景视频

把一段 mp4 丢到 `assets/media/space.mp4`，页面会自动检测并铺在点云下面。没有就用程序化生成的暗绿色场景。

## 发布

第七屏点「发布」后，bridge 会跑一遍 `tools/publish.py`：

1. 从 `work/<job>/deliver/` 取 GLB / PLY；
2. GLB 贴图降到 1024 长边、转 JPEG（骨骼与几何一个字节不动）；
3. 写 `dist/gallery/models/<id>.glb`，点云同名 `.ply`；
4. 在 `dist/gallery/catalog.json` 里登记一条；位置首次定死，之后刷新不跳。

同一任务重复发布只覆盖、不追加，改名字直接带参数再发一次：

```bash
.venv/bin/python tools/publish.py --latest
.venv/bin/python tools/publish.py --work work/<job> --name 薄荷 --owner 阿岚 --species 琥珀天蚕蛾
.venv/bin/python tools/publish.py --latest --max-side 512      # 还想更小就再降一档
```

一个 6 万面的标本实测：原始 44.6 MB → 14.0 MB。其中贴图 30.9 MB 压到 0.3 MB，
几何 13.7 MB 压不动——要更小得做网格简化，不在当前依赖里，暂时不做；
公网开 gzip 传输还能再省一半左右。

## 公网提速

图谱端是「首屏一堆小图 + 点开才拉模型」，慢一般慢在四处，按影响从大到小：

| 环节 | 之前 | 现在 | 怎么做的 |
| --- | --- | --- | --- |
| 首屏 three.js | 1.2 MB + GLTFLoader 106 KB 无条件下载 | 0 | `js/gallery.js` 里把 `specimen.js` 改成 `await import()`，点开模型才拉 |
| 抠图（2.5D 粒子源） | 1024² PNG 约 500 KB / 只 | 约 86 KB / 只 | `publish.py` 默认落 WebP（`--cutout-format png` 可退回） |
| 打开模型的灯箱几何 | 6.0 MB | 1.1 MB | `static.sh` 预压成 `enclosure.bin.gz` + `gzip_static` |
| 详情屏森林底图 | 1.45 MB PNG | 105 KB WebP | 换成 `assets/model-forest.webp` |
| 清单 / 每屏刷新 | 每次 `?t=` 时间戳整份重下 | 304 空响应 | 清单 max-age=60 + ETag，页面不再拼时间戳 |

另外：`gallery.html` 加了 `preconnect` 到 COS 域名（省 1–2 个握手），CSS/JS 直接写死路径交给 ETag，
`static.sh` 的 nginx 增加 `sendfile / tcp_nopush / keepalive`、`/assets/` 7 天长缓存。

**还得在控制台做两件事**（代码解决不了）：

1. **别用 `http://<IP>:8080`**。非标端口在部分移动网 / 公司网关会被限速甚至直接拦；给域名配 443 +
   `certbot --nginx`，HTTP/2 和长连接才有意义。`js/agent.js` 的 `GALLERY_URL` 跟着改。
2. **给 COS 挂 CDN**。现在模型、抠图、帧全在 `cos.ap-beijing` 源站，跨省/跨网用户每个文件都要握手到北京，
   源站也不做 Brotli。开腾讯云 CDN（或 Cloudflare）回源到桶，再把 `catalog.json` 里的绝对 URL 换成 CDN 域名，
   边缘命中后首屏能再降一大截。CDN 开着的话，`tools/cos.py` 那边的 7 天缓存正好复用。

还有两点值得顺手做：

- **重烘焙老条目**：现有 3 条的 `frames/*.jpg` 是无 alpha 的旧烘焙，前端会拒收并退回现场采样（1024² 采
  26 万点，手机上要卡一下）。`--bake` 现在默认出 WebP，重发即可：
  `.venv/bin/python tools/publish.py --latest --bake --upload`
- **模型与页不同源**：模型走 COS、页面走 nginx，每次打开都是新连接。CDN 挂上后让两边同域，能复用连接与 DNS。

### 域名 + 443

**备案的边界说清楚**：墙拦的是「域名 → 境内 IP 的 80 / 443」这一种组合。不碰它就不用备案——
域名解析到境外节点、或回源走非标端口，都不触发备案；直接用 `IP:8080` 也不需要，只是没有证书、部分网络会拦端口。

| 路 | 拿到什么 | 代价 | 备案 |
| --- | --- | --- | --- |
| A. 自有域名 + 境内服务器 443 | `https://probe.example.com`，国内最快 | 主体资料 + 1–3 周 | 要 |
| B. 域名挂 Cloudflare 橙云，回源 8080 | `https://probe.example.com`，5 分钟 | 国内走境外节点，延迟略高 | 不要 |
| C. `deploy/pages.sh` → Cloudflare Pages | `https://xxx.pages.dev`，自带证书 | 同上，模型仍在 COS | 不要 |

不做备案就走 B 或 C，A 那套 `deploy/https.sh` 完全可以不碰。

**C（推荐，零服务器）**：`bash deploy/pages.sh` → 拖 zip 到 Pages → 得到 `https://xxx.pages.dev`。
包里已经带 `_headers`（html/js/css 短缓存，`assets`、`lib-external` 长缓存），Cloudflare 自动 brotli，不用预压 `.gz`。
要自己的域名就在 Pages → Custom domains 加，域名 NS 交给 Cloudflare，境外节点不需要备案。

**B（想留着现有 nginx 和 COS）**：域名 NS 也交给 Cloudflare，橙云开启，A 记录指向任意占位 IP 都行（CF 只做代理），
源站端口保持 8080（CF 支持回源到 8080），SSL/TLS 模式选 **Flexible**（源站是纯 http；哪天服务器自己装了证书再改 Full）。服务器上一行配置都不用改，
`deploy/static.sh` 照旧跑；别人访问 `https://你的域名/`，回源是 `http://你的域名:8080`，
域名从头到尾没解析到境内 IP，备案墙绕开。就这样也**不要**去碰 A 路的 certbot——服务器装证书没意义，证书在 CF 边缘。

**A（真要备案时才用）**：服务器端已脚本化（域名 A 记录指到本机之后）：

```bash
scp deploy/https.sh root@<公网IP>:/tmp/
ssh root@<公网IP> 'bash /tmp/https.sh probe.example.com'
EMAIL=me@example.com bash /tmp/https.sh probe.example.com   # 顺便登记到期提醒
```

脚本会：改 `server_name` → 判断 80 在谁手里（空闲/nginx 走 HTTP-01 自动签；被别的进程占就走 DNS-01 手动加 TXT）
→ 给**同一个 server 块**补 `listen 443 ssl http2`（location 规则只留一份）→ 自检并打印安全组、`GALLERY_URL` 该改什么。

两个坑已经处理掉：

- 80 被别的业务占着时，脚本不写 http→https 跳转块，也不会去抢 80，用户直接输 `https://`。
- 之后重跑 `deploy/static.sh` 换标本，会认 `/etc/letsencrypt/live/<域名>/` 自动把 443 写回来，不会把 HTTPS 弄丢。

顺手记三条：

- 走 B / C 时 `js/agent.js` 的 `GALLERY_URL` 换成 `https://<最终域名>/`，别留 `http://IP:8080`。
- 境内 CDN（腾讯云 / EdgeOne 境内加速区）不能代理未备案域名，免备案只能用境外加速区或 Cloudflare。
- 只有走 A 才需要 `certbot renew --dry-run`；B / C 的证书 Cloudflare 自动续。

## 硬件拍照键

设备端（WebView / 蓝牙按键）回调这个全局函数，等同于按下屏幕上的拍照按钮：

```js
window.onHardwareCapture()
```

## 当前状态

- 无构建步骤。生成端需要 `tools/bridge.py`；图谱端任何静态服务器都能开。
- three.js 已本地化，断网可用。
- 生成的 GLB 原始约 44 MB（6 万面 + 3 张 2048 PNG），发布时瘦身到约 14 MB；面数用 `FACE_COUNT` 调（默认 60000）。

### TokenHub 充值 / 开通

3D 走 TokenHub 极速版、或要开 AI 抠图的图像编辑时，都要求账号能后付费：

| 用途 | 链接 |
| --- | --- |
| 开通在线推理后付费（视觉 / 3D 模型） | https://console.cloud.tencent.com/tokenhub/inference |
| 账户余额充值 | https://console.cloud.tencent.com/expense/recharge |
| API Key 管理 | https://console.cloud.tencent.com/tokenhub/apikey |
| ai3d 资源包（直连通道） | https://console.cloud.tencent.com/ai3d/packages |

极速版接口文档：https://cloud.tencent.com/document/product/1823/137175

### 资源包怎么扣（直连通道）

混元 3D 资源包按**积分**计，页面列名写的是“次”：

| 项 | 积分 |
| --- | --- |
| 专业版 Normal（带纹理） | 20 |
| + EnablePBR | 10 |
| + FaceCount（自定义面数） | 10 |
| + MultiViewImages | 10 |
| 极速版 图/文生 3D | 15 |

所以默认参数（6 万面 + PBR）= **40 积分/次**。想省：`GEN_PBR=0` 省 10，`FACE_COUNT=0` 省 10（不传面数，但会用云端默认面数，模型会很大）。生成失败不扣积分。
- 自动绑定按几何推断，足链左右数量以实际检出为准；单图未见结构属模型推测，不含 IK 与动画。

## 部署

### 图谱端（推荐）：服务器上只要 nginx

生成只在本机跑，公网机器上没有任何凭证、没有 Python、没有 `.venv`。

本地打包：

```bash
bash deploy/pack.sh --gallery /tmp/gallery.tar.gz
```

上传并在服务器上执行一次 `deploy/static.sh`：

```bash
scp /tmp/gallery.tar.gz deploy/static.sh root@<公网IP>:/tmp/
ssh root@<公网IP> 'bash /tmp/static.sh /tmp/gallery.tar.gz'          # 用 IP 访问
ssh root@<公网IP> 'bash /tmp/static.sh /tmp/gallery.tar.gz probe.example.com'   # 用域名访问
```

脚本做五件事：停掉并删除旧的生成端 systemd 服务、删掉 `/etc/life-probe.env` 里
残留的 AK/SK、装 nginx、解包到 `/var/www/life-probe`、预压模型并写好站点配置。
跑完放通 80 端口就能访问。

之后每发布一只新标本，重复「打包 → scp → 跑一遍 static.sh」即可；
它会先清空 `models/` 再解包，所以服务端和本地 `dist/gallery` 始终一致。

不想开服务器的话，把 `dist/gallery/` 整个同步到对象存储 + CDN 也一样，页面不认后端。

### 生成端也放服务器（可选）

不想占着本机常开，可以用 `deploy/lighthouse.sh` 把生成端跑在腾讯云轻量上
（systemd 常驻 + 访问口令）。这条路会把 `/api/forge` 暴露到公网（口令保护），
图谱端仍建议单独走上面的静态方案，两边互不影响。

凭证必须是腾讯云正式 AK/SK（`ai3d.tencentcloudapi.com`），IDE 的临时 token 只在装了 CodeBuddy 的机器上有：

```bash
TENCENTCLOUD_SECRET_ID=... TENCENTCLOUD_SECRET_KEY=... \
  bash deploy/lighthouse.sh '访问口令' 80
```

本机开发同理：把凭证写进 `.env.local`（`source .env.local`）后双击 `start.command`。
`start.command` 默认真实生成，缺凭证会报错退出；要回放演示用 `LIFE_MODE=replay ./start.command`。

### EdgeOne 图谱更新（2026-12）

现有 EdgeOne 项目 `lifeprobe-cn` 绑定 GitHub `main`。根目录 `edgeone.json` 指定
`node deploy/build-edgeone.mjs` 构建，并只发布 `dist/edgeone/`。公网 `/` 与 `/gallery.html`
都是图谱；仓库根目录的 `index.html` 继续用于本地拍照生成流程，不会被改写或上传到公网。
本地正式发布后通过 iframe 打开公网 `gallery.html?embed=1`；本机 replay 演示可离线预览。

`assets/gallery/` 保存已准备好的透明动画帧及源数据签名，构建不依赖 Python、Chrome 或云凭证。
云端清单始终优先，仅源图、布局、类型和原动画帧都匹配时使用同源缓存；新发布的标本不会被旧包覆盖。
缺失或旧 JPG 帧可用 `tools/prepare_gallery.py --stage assets/gallery` 在本机补烘，再提交更新。
这一步需要 Python requests、Pillow 和 Chrome；本地缓存位于 `dist/gallery/edgeone-cache/`，不进版本库。

验证：`node --test tests/*.test.mjs`，然后 `node deploy/build-edgeone.mjs`。
提交并推送 `main` 后 EdgeOne 自动部署。页面、代码和清单重新校验缓存，带版本路径的动画帧使用长缓存。
图谱以 640 × 1080 竖屏为主要验收尺寸，名称卡片限制在画面内。
图谱同屏在途上限为 8；约三分钟一程，底边分区随机出场，途中包含横向探索段，按弧长平稳移动。头部朝向跟随路径；先显示可用第一帧，后台补齐动画。
`assets/gallery/pose-overrides.json` 保存经原图核对的头尾定位修正，仅匹配同一源图时应用。可用 `--only <id...>` 只重烘指定条目。

`deploy/ship.sh` 仍可生成供**直接上传类型项目**使用的完整 ZIP，但当前 GitHub 项目应沿用自动构建部署。
