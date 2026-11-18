# 三图筛选、图像编辑与单图生成接口

## 使用已安装的官方生成脚本

加载 buddy-multimodal-generation 后，用当前加载返回的 skill 目录取得 scripts/buddy-multimodal-generation.py，并作为 --generator-script 实参传入本技能适配器。不要自行寻找猜测的 app.asar 路径；不要复制网络网关和签名实现。

调用 connect_cloud_service 后，仅使用当前任务的 clientTempToken，进程执行内传递 --token 或通过非交互 stdin 传入 --token-stdin。不要存入 JSON、源代码、Shell脚本、日志、记忆、环境配置或技能包。不将旧会话里的凭证用于新任务。

## 参数映射

| 内部内容 | 官方脚本参数 / 请求字段 |
|---|---|
| 唯一选中图的透明底 RGBA PNG 抠图（保留 alpha） | --image-base64 / ImageBase64 |
| 未选中候选图与三图评估记录 | 仅本地溯源，不上传、不映射生成字段 |
| 版本 | --model 3.1 |
| 材质 | --enable-pbr |
| 类型 | --generate-type Normal |
| 面数 | --face-count 200000，允许10000–1500000，取官方脚本与服务共同支持范围 |
| 查询 | status <原job_id> --type 3d |

接收 `candidates` 中 X/Y/Z 三张原图，快速识别首张可用图，填写 `selected_axis` 和选中项 `assessment.valid: true`，进入生成式图像编辑。未检查候选可省略 `assessment` 或保留 `valid: null`；选图说明为可选字段。将实际编辑结果与原图来源记录为 `primary`，设置空 `views`，快速确认主体和背景后批准并送入3D生成。三图全无效时反馈上游重拍。

`axis` 仅是相机方向；选中项 `view` 可记录实际 front/top/left/right/back/bottom/left_front/right_front，无法判断则省略并输出 unknown。该标签只用于溯源，不作为 ViewType 发送。`generate_model.py` 校验主图对应选中来源，拒绝非空 `views`、错选来源或直接上传原图，只传一份 ImageBase64。禁止使用 `--multi-view`、MultiViewImages 或三图拼接。

普通图生3D不同时附Prompt。本技能的生成主图统一使用透明底 RGBA PNG，宽高严格大于128且小于5000。适配器解码检查 alpha，拒绝 RGB 白底图、JPEG、全不透明、全透明空图及没有 alpha=0 背景的整体半透明图；将通过校验的 PNG 原始字节直接编码上传，不合成白底。原始候选仍可使用 jpg/png。唯一输入PNG原始字节控制在5.8MB以内，Base64控制在7.8MB以内，留足服务6/8MB限额安全余量；用等比缩放减小负载并保留 alpha，不压扁昆虫。透明 PNG 的云端实际生成效果仍需实测。

官方返回可能为：

```json
{"status":"DONE","raw_result":{"ResultFile3Ds":[{"Type":"GLB","Url":"https://.../model.glb"}]}}
```

适配器兼容 result_files 与上述原始结构。只下载GLB，先检查HTTP状态，使用临时文件，再验证GLB版本、长度和chunks；不把OBJ压缩包、预览PNG或HTML当成GLB。签名产物URL只在项目运行目录保存，禁止随技能包分发。

## 恢复与错误

- 将官方stderr中的Job submitted即时保存到 job_state.json，但绝不记录token。
- 原脚本poll5秒最多600秒，退出码3为未完成或轮询超时。使用 --resume-job 查同一任务；仅查询不会创建第二个模型。
- 本地已有job ID时阻止重新submit，即使先前网络中断也不能默默另开生成。
- 下载失败保留该job ID和结果，只下载原产物/查询原任务。未知状态不是成功。
- 依赖缺失、服务拒绝、网络失败或所选图片无效时展示实际错误；不得换成虚构输出、三图融合或硬编码样例模型。单图生成是明确的工作流，不是隐式降级。

## 生成式图像编辑

使用支持原图、文本指令与透明输出的图像编辑服务，将选中原图提交为编辑输入，要求提取昆虫、去除拍摄舱背景、输出居中的透明底 RGBA PNG 虫体图，背景 alpha=0，不添加白底或绘制棋盘格。保持主要形态、姿态、颜色、纹理和边缘自然透明度，接受轻微细节变化；快速确认主体可用并检查真实 alpha 后进入3D生成。服务不支持透明输出时反馈能力缺失，不用白底结果替代。

将编辑结果保存为独立 RGBA PNG，不转换为 RGB 或 JPEG。`prepared_manifest.json` 保留三候选与 `selected_axis`，在 `primary` 中填写选中 `axis`、实际 `view` 或 unknown、原图 `source`、透明结果 `path`，在 `quality` 中记录 `method: generative_image_edit`、`approved: true` 和简短 `review_note`，顶层设置 `views: []` 与 `requires_review: false`。本地抠图路径同样将 `primary.path` 直接指向 `*_cutout.png`；白色、深色及棋盘格仅用于内部对照预览，不作为生成输入。

当前已核对的官方图片命令提供文生图，图像编辑服务的具体接口尚待接入。使用实际配置的服务参数与认证，配置完成后验证原图编辑效果和延迟。原有 `prepare_images.py` 与 `setup_env.py` 保留为历史本地抠图实现。

## 核对来源

2026-11-12核对：
- https://cloud.tencent.com/document/product/1804/123447 ：Model3.1、主图与Prompt互斥、多视角值及总尺寸限制。
- https://cloud.tencent.com/document/api/1804/120828#ViewImage ：ViewType、ViewImageUrl、ViewImageBase64字段；结构页枚举可能落后于提交页版本，以提交页Model3.1说明为准。
- https://github.com/danielgatis/rembg ：CPU依赖与模型选择。
- https://raw.githubusercontent.com/danielgatis/rembg/main/rembg/bg.py ：only_mask与post_process_mask实际签名。
