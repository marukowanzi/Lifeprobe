---
name: insect-multiview-rig
description: 本技能用于接收上游透明立方体拍摄舱的X/Y/Z三张昆虫照片，快速识别首张可用图，通过生成式图像编辑去背景并进行单图生成3D，再按新模型解剖结构定位骨骼、FK蒙皮和验证，最终同时交付带纹理与骨骼的GLB及其表面采样PLY点云。适用于三相机昆虫照片筛选、AI去背景建模、昆虫模型绑骨骼及天牛/甲虫/蝴蝶/蜻蜓等昆虫资产制作。
agent_created: true
---

# 昆虫三图筛选、单图建模与骨骼绑定

执行“接收三张照片 → 快速识别首张可用图 → AI图像编辑去背景 → 单图生成3D → 定位骨骼 → FK蒙皮 → 验证 → 导出点云 → 交付GLB与PLY”。由 Agent 完成图像识别、编辑调用、内部清单和骨骼配置。

上游使用透明立方体拍摄舱，X/Y/Z各配置一个相机。用户观察实时画面并控制拍摄，本技能找到首张可用图后交给生成式图像编辑，以透明底 RGBA PNG 虫体结果直接作为3D输入，不合成白底，接受轻微细节变化。

## 交付约定

- 同时交付 `<昆虫名>_rigged.glb` 与 `<昆虫名>_pointcloud.ply`。GLB内嵌几何、UV、PBR纹理、FK骨骼层级、逆绑定矩阵和蒙皮权重。
- 默认交付静置绑定姿态和可编辑FK骨骼；动画按用户要求另行扩展。
- 从验证通过的最终GLB表面按三角形面积采样10万个点，默认配色为荧光绿 `#39FF14`（RGB 57、255、20），保存XYZ、法线与RGB，保持GLB的世界坐标、方向、原点和比例。GLB保留原有PBR纹理，点数支持按需调整。
- 将点云展示效果设为荧光绿色点、自发光与Bloom光晕。PLY保存点颜色，展示端配置发光材质和后处理。
- 将PLY说明为生成网格的静态表面采样；将单图未见结构说明为模型推测。按实际结果说明FK编辑能力和模型精度。
- 将抠图、投影、配置和报告保存在项目独立工作目录，用于内部检查；向用户呈现GLB和PLY两个成品。技能包或消息发送按用户要求提供。

## 1. 快速识别一张可用图

1. 接收同次拍摄的 X/Y/Z 三张原图及相机轴标签，按上游提供的顺序查看。
2. 判断虫体是否清楚、主要轮廓是否完整到足以抠图。找到第一张可用图后，立即将其送入抠图和单图生成；当前图无法读取或不合格时查看下一张。
3. 三张都不合格时反馈上游重拍。
4. 创建内部 `input_manifest.json`，参考 `assets/input_manifest.blank.json` 与 `assets/input_manifest.example.json`。保留三个候选的 `axis` 和原图绝对 `path`，填写 `selected_axis`，将选中项的 `assessment.valid` 设为 true。其余候选保留待检查状态；评估说明和选择理由为可选字段。选中项按需补充实际 `view`；解剖视角无法判断时记为 `unknown`。
5. 在当前项目创建独立工作目录，保留原图。为3D生成、骨骼和点云脚本准备现有 Python 3.11–3.13隔离环境及NumPy、Pillow、requests，后续统一使用该环境的Python。
6. 加载当前多模态生成技能，取得官方3D生成脚本的实际路径，通过 `--generator-script` 传入。图像编辑使用已配置且支持原图输入与文本指令的接口；尚未配置时反馈图像编辑服务待接入。

## 2. 生成式图像编辑去背景

1. 将选中原图作为编辑输入，使用以下指令：

   > 提取图片中的昆虫，去除拍摄舱和其他背景，输出带真实 alpha 通道的透明底 RGBA PNG 虫体图，背景像素 alpha=0。保持虫体主要形态、姿态、颜色和纹理，保留可见足、触角和翅膀及边缘自然透明度，主体居中，四周留少量透明边距。不要添加白底、其他背景色或绘制棋盘格。

2. 接受轻微细节变化，以主体清楚、主要形态接近原图为通过条件。明显变形、背景残留时重试。原图持续无法处理时继续查看剩余候选。
3. 将实际编辑结果保存为 `<work>/prepared/edited.png`，使用保留 alpha 的 RGBA PNG，建议1024×1024；宽高严格大于128且小于5000，必要时等比缩放并保留透明通道以满足传输预算。
4. 基于 `input_manifest.json` 创建 `<work>/prepared/prepared_manifest.json`，保留 `candidates` 和 `selected_axis`。填写一个 `primary`：`axis` 为选中相机轴，`view` 为选中项实际视角或 `unknown`，`source` 为选中原图绝对路径，`path` 为透明底 PNG 编辑结果绝对路径。
5. 快速检查通过后，在 `primary.quality` 中记录 `method: generative_image_edit`、`approved: true` 和简短 `review_note`，设置顶层 `views: []`、`requires_review: false`，将该编辑结果送入单图3D生成。

## 3. 单图生成3D

1. 执行生成脚本 `--dry-run`，检查清单包含一张与选中来源对应的透明底 RGBA PNG 主图、空 `views`，以及合规的图片尺寸和传输预算。检查主图同时具有非空虫体与 alpha=0 的透明背景，拒绝白底、全不透明或全透明空图；清单不符合单图输入结构时反馈具体错误。
2. 调用 `connect_cloud_service`，取得当前任务的 `clientTempToken`，仅在本次进程执行中传入 `--token`。凭证保留在本次调用内存中，持久化输出保持脱敏；缺少凭证时反馈连接失败。
3. 通过适配器调用官方脚本：

```bash
"<venv-python>" "<skill-dir>/scripts/generate_model.py" --manifest "<work>/prepared/prepared_manifest.json" --work-dir "<work>/generation" --generator-script "<官方脚本实际绝对路径>" --face-count 200000 --token "<仅本次运行值>"
```

- 默认选择混元3D 3.1、Normal、PBR、20万面，以选中图的透明底 RGBA PNG 抠图作为唯一 `ImageBase64` 输入，保留 alpha 并直接上传原始 PNG 字节，不进行白底合成。使用图像输入模式，在进程内组装base64参数。
- 取得任务ID后，保存 `job_state.json` 与 `result.json`，后续查询和下载使用同一任务。退出码3表示待完成或轮询超时，通过 `--resume-job <原job_id>` 继续查询；凭证过期时刷新凭证后续查原任务。
- 下载失败时重试原产物下载或原任务查询。任务状态为DONE、GLB下载完整且文件头验证通过后，进入骨骼定位。
- 阅读 `references/api_reference.md` 核对接口参数；服务或下载失败时返回实际错误和原任务状态。

## 4. 根据新模型定位骨骼

```bash
"<venv-python>" "<skill-dir>/scripts/inspect_model.py" --model "<work>/generation/generated.glb" --out "<work>/inspection"
```

1. 查看从生成GLB渲染的XY、XZ、ZY正反六张内部正交投影，确认背腹、头尾、翅膀和肢体结构。模型缺足、触角粘连或背景残留时先修复，必要时反馈上游重拍。
2. 阅读 `references/rigging.md`，创建新模型专属 `rig_config.json`，填写实际 `source_sha256`，以GLB场景世界坐标记录关节。
3. 参考 `assets/rig_config.blank.json` 与 `assets/rig_config.example.json` 了解配置结构。根据当前模型重新定位关节；旧天牛样例用于匹配其hash的历史模型回归。
4. 使用 `inspect_model.py --metadata <projection.json> --projection XY --point <px> <py>` 从投影估算XYZ，再用另一投影复核深度，分清交叉腿和翅膀的空间位置。
5. 建立胸部根、头、腹部等刚性躯干节点；按模型中的足建立髋、股、胫、跗分段，按触角长度和弯曲度建立双触角链，为可见翅膀建立wing链。
6. 按父节点在前的顺序列出 `joints`，为附肢填写 `chains`，将末端设为 `terminal: true`，根据实际解剖填写 `anatomy`。检查生成结构与期待肢体数量，修复缺失后继续。
7. 填写head、thorax、abdomen的 `body_regions` 多边形；存在投影重叠时添加 `depth_range` 或选择另一投影，使体壳和附肢正确分区。

## 5. 绑定与验证

```bash
"<venv-python>" "<skill-dir>/scripts/rig_model.py" --model "<work>/generation/generated.glb" --config "<work>/rig_config.json" --out "<work>/insect_rigged_candidate.glb" --report "<work>/rig_report.json"
"<venv-python>" "<skill-dir>/scripts/validate_rig.py" --model "<work>/insect_rigged_candidate.glb" --config "<work>/rig_config.json" --report "<work>/validation.json"
```

- 保留UV和嵌入PBR贴图，将场景节点变换烘焙进网格。按三维附肢分段生成邻近权重，每顶点最多关联两根骨骼，关节附近平滑过渡，体壳采用刚性绑定。
- 使用脚本支持的GLB结构：已解码的普通三角网格、常规accessor、内嵌图片和静态几何。遇到压缩、稀疏accessor、外链图片、已有骨骼或动画、非三角面、morph等结构时，先反馈兼容性问题并完成转换。
- 验证mesh.skin、JOINTS_0、WEIGHTS_0、骨骼层级和逆绑定矩阵；检查非末端关节的顶点影响、权重归一和静置恢复。对附肢进行局部三轴15度变形测试，确认附肢运动、体壳稳定、数值有限和边缘拉伸合理。
- 对绑定后的模型生成内部投影，与输入模型和选中照片对比。测试或视觉检查失败时重新定位关节、调整分区和权重，再次验证。
- 验证通过后，将candidate复制到新的最终GLB路径，保留原图、原模型和已有交付物。

## 6. 导出点云

阅读 `references/pointcloud.md`，对最终GLB执行或复用内容hash匹配的骨骼验证报告，然后导出点云：

```bash
"<venv-python>" "<skill-dir>/scripts/export_pointcloud.py" --model "<最终GLB绝对路径>" --validation "<匹配最终文件的骨骼验证JSON>" --out "<work>/<昆虫名>_pointcloud.ply" --points 100000 --seed 42 --color-mode neon-green --report "<work>/pointcloud_validation.json"
```

- 确认骨骼验证 `passed=true` 且 `output_glb_sha256` 匹配最终GLB。
- 按三角形真实表面积采样，插值得到XYZ与单位几何法线，将点颜色设为荧光绿RGB 57、255、20，输出binary little-endian PLY。需要原纹理配色时使用 `--color-mode texture`。
- 为点云展示端配置绿色自发光点材质与Bloom后处理；PLY头部注释和内部报告记录配色及展示提示。
- 使用GLB静置绑定姿态的世界坐标。输入姿态或透明材质超出脚本支持范围时，反馈具体问题并处理后重试。
- 验证点数、坐标范围、有限数值、单位法线、PLY字段和字节数，回读文件确认保存完整。查看内部投影检查细长足和触角的采样覆盖，需要时提高点数。

## 7. 呈现成品

调用 `present_files`，一次传入最终GLB与最终PLY两个绝对路径，GLB在前。说明已完成图片筛选、抠图、3D建模、FK绑定和彩色点云导出，附实际关节数、点数和模型限制，注明GLB带骨骼、PLY为静态点云。任一阶段失败时，说明当前进度与待处理问题。

## 回归验证

- 执行 `scripts/test_single_image.py`，测试快速选图、生成式编辑结果的单图输入与上传、任务恢复和结果确认；编辑服务接入后实测去背景效果和延迟。
- 执行 `scripts/example.py --model <与样例hash一致的未绑定天牛GLB> --out <项目内新测试目录>`，测试纹理、模型hash、坐标变换和可变触角关节数；缺少匹配样例时记录跳过。
- 执行 `scripts/test_pointcloud.py --work-dir <项目内新测试目录>`，测试面积采样、纹理RGB、世界坐标、法线、固定种子和PLY回读；加 `--model <已验证GLB> --validation <匹配hash的验证JSON>` 检查真实昆虫点云。
- 参照 `references/rigging.md` 与 `references/pointcloud.md` 记录验证范围，分别说明视觉鉴别、真实抠图、离线回归和云端端到端流程的实际测试结果。
