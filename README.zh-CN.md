# Embedded Toolkit — 嵌入式工程工具箱

使用 Python 3.12 与 PySide6 开发的离线桌面工具。默认简体中文，支持英文、
浅色、深色及跟随系统主题。无需登录，不采集或上传数据，不提供直接烧录硬件的功能。

当前版本 **0.1.0**：提供十个可操作的工作区。它是首个功能实现版本，
不代表已经通过需求中全部 v1.0 验收条件。已验证结果及待验证事项见
[验证报告](docs/VALIDATION.md) 和 [需求交付矩阵](docs/REQUIREMENTS.md)。

## 启动

Windows 10/11 x64 或 Ubuntu 22.04/24.04，Python 3.12：

```powershell
uv sync --locked --extra dev --python 3.12
uv run --no-sync embedded-toolkit
```

也可以在 Python 3.12 环境执行 `python -m pip install -e ".[dev]"`，
然后执行 `python -m embedded_toolkit`。

便携版请先解压整个 ZIP，再启动目录中的 `EmbeddedToolkit.exe`；
`_internal` 目录必须与 EXE 保持在一起，不需要另行安装 Python。

## 功能

- 串口调试：本地串口和明确标注的 `loop://` 回环端口，后台收发、周期/文件发送、
  指令收藏、原始 RX 记录、断线处理与重连。
- 寄存器：8/16/32/64 位、点击 bit、位域模板、批量表达式、冲突检测及 C 代码。
- 固件：BIN/HEX/ELF32/64 元数据、散列、Section/符号信息与文件转换；
  HEX 流式解析，ELF 表、名称及解压数据受明确资源预算限制。
- 二进制：分页查看、编辑/填充、撤销重做、搜索、分块比较和报告导出。
- CRC：全部需求预置算法、自定义参数、反射/非反射、文件范围及多种散列。
- 转换：整数/字节序、字符编码、Base64、IEEE 754、位运算、代码数组和存储单位。
- Flash：分区表格与 JSON 双向编辑、非法输入保留、旧 JSON 配置兼容、四种示例、
  比例图、范围/对齐/文件大小检查、合并与回读。
- 协议：固定/长度/分隔符帧、半包粘包、重同步、字段及校验配置、串口联动。
- 日志：分页、关键词/正则/时间/等级过滤、精确子串高亮、统计、完整记录导出，
  支持部分行续写、重命名轮转和文件替换的实时追踪。
- 设置：窗口位置、主题、语言、串口配置、指令、位域模板、CRC 与协议/分区配置。

详见 [使用说明](docs/USER_GUIDE.md)。示例地址和 Flash 粒度只是演示，
请以芯片手册为准。未知 BIN 加载地址不会被当作真实硬件地址。

Flash 计算始终使用最后编辑的表格或 JSON；输入无效时保留原文并报错，不回退到旧布局。
日志单元格每条最多绘制 8192 个字符并显示省略提示；复制使用模型保留的预览
（每条最多 256 KiB 原始数据对应的文本），完整原始记录应使用导出。
追踪等待部分行补齐后显示，轮转时先读取旧文件剩余内容；轮询间隙内已出现又删除的文件无法恢复。
固件输入与导出镜像采用不同资源限制，具体预算及调整方法见
[固件解析资源限制](docs/FIRMWARE_LIMITS.md)。

## 检查和构建

```powershell
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync pytest --cov --cov-report=json --cov-report=xml
uv run --no-sync python scripts/check_coverage.py coverage.json
uv run --no-sync python benchmarks/large_files.py --size-mib 1024
uv run --no-sync python scripts/build.py
```

基准只使用程序生成的文件，自动清理临时输入；原始结果保存在
`docs/BENCHMARK.json`。测试不需要真实硬件。

配置存放于 Qt 标准应用配置目录。损坏配置经用户选择恢复后保留原文件。
默认不保存固件内容和串口通信内容。所有提交保留在本地，未推送远程或发布 Release。

源码采用 MIT License，依赖许可见 [第三方声明](THIRD_PARTY_NOTICES.md)。
