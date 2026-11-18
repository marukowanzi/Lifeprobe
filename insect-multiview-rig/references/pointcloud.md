# GLB与彩色点云双模型输出

## 默认约定

同时交付 `<昆虫名>_rigged.glb` 与 `<昆虫名>_pointcloud.ply`。GLB是内嵌PBR材质、UV与FK骨骼蒙皮的网格模型。PLY是从该GLB静置绑定姿态的三角面采样得到的静态点云，不保存骨骼，不独立重新建模。

默认导出荧光绿色PLY、100000点、seed=42，点颜色为 `#39FF14`（sRGB 57、255、20），GLB保留原有PBR纹理。使用 `--color-mode neon-green` 选择荧光绿，使用 `--color-mode texture` 保留来源纹理颜色。需要更细密的触角或很小的足端时提高至300000或更多，脚本支持1000–2000000点；保持原点、坐标轴、朝向和比例。

展示端采用自发光绿色点材质和Bloom后处理，形成绿色荧光与柔和光晕。PLY保存RGB，发光效果由渲染器实现；文件头的 `render_hint` 注释和内部报告记录推荐显示方式，展示端按此配置。

区分网格采样点云、真实扫描点云与3D Gaussian Splatting。该技能不包含相机标定、深度传感器、独立摄影测量点云或高斯泼溅训练。若用户明确需要独立扫描重建或高斯泼溅，先澄清/另建流程，不能以PLY网格采样冒充。

## 采样与颜色

- 从当前GLB实际场景三角形计算世界表面积，以面积为权重选面，在面内使用均匀重心采样，不仅复制原始顶点，减少拓扑密度不均的影响。
- 根据同一重心坐标插值位置和顶点法线。荧光绿模式将所有采样点赋为sRGB 57、255、20；纹理模式插值UV，合成GLB材质baseColorTexture、baseColorFactor与COLOR_0，支持wrapS/wrapT和KHR_texture_transform。两种配色使用相同的表面采样和世界坐标。
- 几何法线为单位向量，不把normalTexture的凹凸细节当成几何形状；不将PBR光照或阴影烘焙到点云RGB。
- 仅处理静置/绑定姿态。对已绑模型检查mesh世界变换和joint×inverseBindMatrix，不正确时拒绝直接采样，避免骨架已变形但点云仍取旧顶点。
- 当前不支持alphaMode MASK/BLEND的透明材质，需要真正alpha-aware采样后才能扩展。不能默默保留透明面上的伪点。外链/压缩纹理或不支持的结构应解码/内嵌后处理。

## 输出与校验

使用binary_little_endian PLY 1.0，每个点27字节：x/y/z/nx/ny/nz为float32，red/green/blue为uchar。只含vertex element，无三角面或骨架element。头部comment保存来源GLB的SHA256、固定种子以及“静态网格采样非独立扫描”标记。

执行：

```bash
"<venv-python>" "<skill-dir>/scripts/export_pointcloud.py" --model "<最终GLB>" --validation "<骨骼验证JSON>" --out "<新PLY路径>" --points 100000 --seed 42 --color-mode neon-green --report "<内部点云验证JSON>"
```

Require `validation.passed=true` 与 `validation.output_glb_sha256` 匹配真实最终文件。点云导出不会重新生成GLB或消耗云生成次数。拒绝覆盖已有文件和源模型。报告仅内部保存，不作为用户第三个交付物。

验证点数、XYZ范围、无NaN/Inf、单位法线、纹理RGB、固定种子可复现、binary字段排列和实际文件长度；保存后全字段回读。PLY包围盒与GLB不要求极值完全相等，因为随机点一般不落在网格边角，但所有点必须落在GLB世界包围盒内且同坐标同尺度。

## 测试边界

历史记录：原纹理配色流程通过8项离线/本地实测，包含面积采样、变换、法线、纹理RGB、固定种子、PLY回读和真实57关节天牛模型点云。

2026-11-14：在项目隔离的Python3.12环境（NumPy2.2.6、Pillow11.3.0）通过10项离线回归，新增验证默认荧光绿RGB、配色切换前后XYZ与法线一致、绿色PLY字段回读、配色/展示提示、原GLB内容保持不变，以及纹理模式兼容性。回归使用合成网格；绿色荧光的Bloom视觉效果需在实际展示端配置后检查。

本次测试完成后，临时环境清理触发本地批量删除确认，测试目录 `pointcloud-test-mrbhzgh3` 暂保留在项目中，等待清理授权。

当前上游三图视觉筛选→唯一选中图真实抠图→云端单图生成的端到端验证仍按 references/rigging.md 处理；旧抠图阻塞不会因输入改为单图或增加点云功能而自动消失。
