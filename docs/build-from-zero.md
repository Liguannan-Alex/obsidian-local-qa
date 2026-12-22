# 从一台 Mac 到可以追问的笔记库

目标是让用户打开一篇记录，找到当时判断的依据，再用另一个场景检验自己有没有理解。下面按实际搭建顺序说明。每一步都有可单独检查的结果，方便只复用其中一部分。

## 第一步　判断电脑能跑什么

参考环境为 Apple Silicon Mac、macOS 14 或更新系统、Python 3.11+、Swift 命令行工具和 Ollama 0.40.25+。本次验证使用 M4 Max、128 GB 统一内存。**搜索和查看收件箱不需要加载模型**，硬件门槛主要来自生成环节。

```bash
sw_vers
uname -m
sysctl -n hw.memsize
df -h "$HOME"
xcode-select -p
swiftc --version
python3 --version
```

缺少命令行工具时执行 `xcode-select --install` 并完成安装。Python 版本过低可以从 [Python 官网](https://www.python.org/downloads/macos/) 安装。已使用 Homebrew 的读者也可执行 `brew install python`。Python 部分只使用标准库。

默认使用 [Muse Glimmer 1.5](https://ollama.com/library/muse-glimmer-1.5)，30B 版本权重约 19 GB。选型时同时考虑权重、推理缓存和其他应用的内存占用。小内存设备可先试检索，再选能输出结构化 JSON 的小模型。其他模型的回答质量需要自行验证。

## 第二步　先让模型独立答题

从 [Ollama 官网](https://ollama.com/download/mac) 安装并打开客户端。在终端运行以下命令。如果设置过远程服务地址，先让本次终端指向本机默认端口。

```bash
export OLLAMA_HOST=127.0.0.1:11434
ollama --version
ollama pull muse-glimmer-1.5
ollama list
ollama show muse-glimmer-1.5
ollama run muse-glimmer-1.5 --think=low --hidethinking "请用一句话解释相机的快门。"
```

看到模型出现在列表并收到正常回答，才说明下载和推理两步都通过。下载中断时可重新执行同一条 pull。模型下载由 Ollama 管理，仓库不分发权重。

这个过程遇到过两个实际问题。

- **版本差一个补丁也可能加载失败。** 0.40.24 拉取该模型时提示需要 0.40.25。核对 [Ollama 0.40.25 发布记录](https://github.com/ollama/ollama/releases/tag/v0.40.25)，更新后重启服务，再检查版本。项目允许更新的稳定版本。
- **推理档位的参数格式会影响交互。** 使用 `--think=low`。把 low 放在空格后面时，测试中它曾被当作一条用户提问。项目的 API 调用直接设置推理参数。

## 第三步　用示例库分开验证检索与生成

```bash
git clone https://github.com/Liguannan-Alex/obsidian-local-qa.git
cd obsidian-local-qa
python3 -IB scripts/check-demo.py
python3 -IB src/cli.py doctor
python3 -IB scripts/check-demo.py --with-model
```

第一条检查在临时目录里复制 7 篇虚构笔记，核对收件箱与主索引的范围。第二条检查独立的 Ollama 进程能否在本机发现模型。第三条会生成一次回答和一次追问，并在临时副本中保存草稿。输出的数字、因果和建议还要按[试用指南](try-it.md)人工检查。

如果只用命令行，现在就可以试一轮连续对话。

```bash
python3 -IB src/cli.py --vault examples/demo-vault chat
```

```text
快门和光圈有什么关系？
/follow 只把快门从 1/250 秒调到 1/500 秒呢？
/search 纸风车
/bye
```

普通问题开启新话题。`/follow` 沿用上一题，`/save` 在确认后写入当前回答。先保存再切换到搜索，搜索会清除上一轮回答的待保存状态。

## 第四步　构建原生窗口

```bash
bash scripts/build-mac.sh
NOTES_VAULT="$PWD/examples/demo-vault" "build/笔记问答.app/Contents/MacOS/NotesDesk" --live-check
open "build/笔记问答.app"
```

构建脚本使用本机架构编译 SwiftUI，生成图标，装入明确列出的四个 Python 模块并做本地签名。应用仍需本机 Python 与 Ollama。建议从源码构建，避免直接分享含有本机解释器路径的构建产物。

首次打开选取笔记库根目录。可以先复制摄影示例到项目目录以外的地方，练习选择、整理与保存。要使用「打开原文」，请先把选定文件夹作为库在 Obsidian 中打开。应用按[Obsidian URI](https://help.obsidian.md/uri)回到对应文件，卡片同时显示片段起始行号。

找不到窗口时，确认上一步构建完整结束。Finder 中也可以直接进入项目的 build 目录，双击「笔记问答」。

## 第五步　从摘录原句到解决问题

早期实现只允许返回几条短句，每篇文章也只选一次关键词附近的内容。问“怎么学摄影”，很容易得到器材清单和学习周期。后来改用了以下做法。

| 环节 | 做法 | 复用位置 |
| --- | --- | --- |
| 识别问题 | 把“怎么学习”视为意图，提取“摄影”等主题，保留“机器学习”等完整术语 | [vault.py](../src/vault.py) |
| 定位来源 | 用标题、正文、别名、标签、资料类型和精确短语排名。回读候选整篇后从多个小节选段，压低重复内容 | [vault.py](../src/vault.py) · [reading.py](../src/reading.py) |
| 组织回答 | 区分解释、比较、行动、学习和整理。学习题先讲清容易混淆的地方，再安排练习和自测 | [reading.py](../src/reading.py) |
| 还原引用 | 让模型返回段落编号，由程序从笔记还原文字和位置。丢弃指向不存在编号的段落 | [reading.py](../src/reading.py) · [bridge.py](../src/bridge.py) |
| 保留上下文 | 只有主动追问才使用上一轮内容。来源变化时要求重新提问，保存前再次检查 | [bridge.py](../src/bridge.py) |
| 本机推理 | 通过 [Ollama 结构化输出](https://docs.ollama.com/capabilities/structured-outputs)约束字段。服务只绑定回环地址，并显式禁用云功能 | [inference.py](../src/inference.py) |
| 呈现 | SwiftUI 用标准输入输出调用 Python。界面显示解读、建议和原文，用户决定是否保存 | [Window.swift](../app/Window.swift) |

这套实现按问题提取相关内容，没有调整模型权重。检索采用关键词、别名和小范围同义词扩展。不建立外部向量库。若专业术语经常找不到，可在笔记的 `aliases` 中列出别名，或扩展 `EQUIVALENTS`，然后用一条正例和两条干扰项做回归测试。

## 第六步　接入自己的记录

先选一个主题明确、内容适合本机处理的小目录，检查[默认排除范围](privacy.md)。普通 Markdown 文件可以直接使用。建议用一篇实践记录做起点，保留当时的判断、看到的证据、结果和下一次会改变的条件。

```markdown
# 窗边的照片为什么模糊

## 当时的判断
我认为纸风车转得太快。

## 观察
旁边完全不动的直尺刻度也模糊。

## 下次验证
先固定机位与对焦位置，保留静止参照物，再单独改变快门。
```

下一次提问可以用“我最初判断漏掉了什么？请换一个场景考我”。先自己回答，再展开原文核对。这是借助问答进行的练习，程序不会自动跟踪成绩或定时训练。

## 配置与排错

| 参数 | 默认值 | 用途 |
| --- | --- | --- |
| `NOTES_VAULT` | 未指定 | CLI 可用 `--vault` 覆盖。桌面程序直接启动时传绝对路径，或用图形选择器 |
| `NOTES_MODEL` | `muse-glimmer-1.5:latest` | 已在本机下载的对话模型，需支持 JSON Schema |
| `NOTES_OLLAMA` | 自动探测 | Ollama 可执行文件的绝对路径 |
| `NOTES_EXCLUDE` | 无额外排除 | 多个目录名用英文冒号分隔，按完整路径段匹配 |
| `PYTHON_BIN` | 自动探测 | 构建脚本及桌面应用使用的 Python 3.11+ 解释器 |
| `OLLAMA_MODELS` | Ollama 默认模型目录 | 仅 CLI 支持指定自定义权重目录。桌面版使用本机默认目录 |

桌面版会把选择的解释器和构建时提供的模型名、可执行文件位置、额外排除项写入构建产物。库路径仅在运行时提供。修改构建参数后请退出旧窗口并重新构建。

```bash
NOTES_EXCLUDE='客户资料:家庭记录' PYTHON_BIN="$(command -v python3)" bash scripts/build-mac.sh
```

用其他模型时，把下面的示例标签改为 `ollama list` 中本机已有的名字。

```bash
export NOTES_MODEL='your-model:tag'
python3 -IB src/cli.py doctor
python3 -IB scripts/check-demo.py --with-model
```

| 现象 | 如何定位 |
| --- | --- |
| 提示找不到 Python | 确认 `python3 --version` 至少 3.11，给 `PYTHON_BIN` 指定绝对路径后重建 |
| 可以搜索，但无法提问 | 先跑 `doctor`，核对模型标签、Ollama 版本、内存与模型存放目录。未安装权重时需显式 pull |
| 检索显示 0 篇 | 检查目标是否为正确目录、文件是否已在本机下载、是否是 UTF-8 Markdown，以及目录是否被排除 |
| 只有草稿导读 | 当前高相关材料主要是综合草稿。补充原始记录，或用更准确的术语查询 |
| 引文准确但推论不对 | 展开原文，检查引用是否真正支持结论。可追问“哪段是原文，哪段只是推断？” |
| 保存时报来源已变更 | 重新提问并核对最新内容，再确认保存 |
| 换库后想回原库 | 点「切换库」重新选择，旧库的待保存回答不会随之切换 |
