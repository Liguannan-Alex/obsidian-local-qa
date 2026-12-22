# 笔记问答 · Obsidian Local QA

在 Mac 上问自己的 Markdown 笔记，展开回答里的编号，就能看到对应的原文、文件和行号。

**[从零搭建](docs/build-from-zero.md) · [用示例库试一次](docs/try-it.md) · [隐私与读写范围](docs/privacy.md) · [English](docs/README.en.md)**

> 为什么两张照片亮度接近，一张的风车叶片更清楚，另一张的背景却更清楚？

在仓库自带的摄影笔记里，这个问题涉及曝光补偿、运动拖影和景深。你可以先让助手对照三篇记录解释原因，再点「接着问」，把场景改成“只调快门会怎样”。最后展开原文，看它引用的是哪次实验。

![笔记问答的 Mac 界面示例，使用虚构的摄影笔记](docs/preview.png)

*界面示意使用虚构材料。实际回答由你电脑上的模型生成。*

## 先花一分钟试检索

有 Python 3.11 或更高版本即可。检索使用 Python 标准库，无需安装模型、Obsidian 插件、向量数据库或 Python 依赖。

```bash
git clone https://github.com/Liguannan-Alex/obsidian-local-qa.git
cd obsidian-local-qa
python3 -IB scripts/check-demo.py
python3 -IB src/cli.py --vault examples/demo-vault search "曝光三角"
```

预期结果是 6 篇普通笔记和 1 篇单列的收件箱笔记。「曝光三角」应命中 3 篇。也可以[下载源码 ZIP](https://github.com/Liguannan-Alex/obsidian-local-qa/archive/refs/heads/main.zip)，解压并进入项目目录，执行最后两行。

## 在 Mac 上开始提问

在 macOS 14 或更新版本上准备 [Python](https://www.python.org/downloads/macos/)、Xcode 命令行工具和 [Ollama](https://ollama.com/download/mac)。本项目实际验证了 Apple Silicon Mac。首次安装、下载权重需要网络。

1. **准备模型。** 启动 Ollama，确认客户端和服务均为 0.40.25 或更新版本。默认使用 [Muse Glimmer 1.5](https://ollama.com/library/muse-glimmer-1.5)，下载约 19 GB，官方建议 Mac 配备 32 GB 内存。已有本地权重可以跳过 pull。

   ```bash
   ollama --version
   ollama pull muse-glimmer-1.5
   python3 -IB src/cli.py doctor
   ```

2. **编译并打开。** 尚未安装开发工具时先运行 `xcode-select --install`，安装完成后回到项目根目录。

   ```bash
   bash scripts/build-mac.sh
   open "build/笔记问答.app"
   ```

3. **选择笔记库。** 初次建议选 `examples/demo-vault`，提问“快门和光圈有什么关系？”。点「展开原文」核对依据。用「切换库」选择自己的文件夹。应用支持根目录下直接放笔记，无需按示例重排文件。

4. **愿意保留再保存。** 点击「存为草稿」并确认后，助手只在所选目录的 `synthesis/` 新建带有原文链接的草稿。它不会改写已有笔记，也不会把自己生成的草稿当成下一轮的事实来源。

有其他支持结构化输出的本地 Ollama 模型？可用 `NOTES_MODEL` 切换。可用内存、实际效果和速度取决于模型与设备。[配置和排错](docs/build-from-zero.md#配置与排错)

## 使用方式

| 想做什么 | 在应用里怎么做 |
| --- | --- |
| 准确找一句原话 | 输入关键词，点「搜原文」或按 ⌘↩。用中文引号限定短语 |
| 理解跨笔记的联系 | 按回车提问，展开编号对应的原文，点标题回到 Obsidian |
| 学习与自测 | 问“我该怎么学习摄影？”，看步骤、练习和自测依据 |
| 沿用上一题 | 点「接着问」，只让下一次提问承接当前回答。普通提问独立处理 |
| 整理一篇 | 点击「整理这篇」，或从 Finder 拖入所选库内的一篇 Markdown |
| 看最新收集 | 打开「收件箱」，单列库根 `00_Inbox/` 中最近 20 篇 |
| 检查文件变化 | 每次检索前自动更新内存索引，也可手动刷新 |

## 只用命令行

```bash
python3 -IB src/cli.py --vault examples/demo-vault status
python3 -IB src/cli.py --vault examples/demo-vault ask "快门和光圈有什么关系？"
python3 -IB src/cli.py --vault examples/demo-vault summary "基础/曝光三角.md"
python3 -IB src/cli.py --vault examples/demo-vault chat
```

交互模式下输入 `/follow 如果光圈不变呢？` 进行追问，`/search 曝光三角` 检索，`/save` 再确认保存，`/bye` 退出。CLI 需要支持 POSIX 目录文件描述符的系统。Windows 原生环境未适配。

## 数据流与边界

```text
选定的 Markdown 文件夹
  └─ 本机内存索引 → 关键词、别名和段落匹配
       ├─ 搜原文 → 显示命中行
       └─ 提问 → 选取证据片段 → 本机 Ollama → 按编号还原出处
                                             └─ 手动确认 → 新建草稿
```

- 应用按需启动独立 Ollama 进程，绑定本机回环地址并关闭云功能。模型没有读写工具。检索不需要模型。
- 默认跳过隐藏目录、`_secure`、`private`、符号链接和硬链接等。**普通目录下的 Markdown 默认可读**，请先检查[完整排除规则](docs/privacy.md)。
- 引用指向原文片段。程序可以核对片段存在，判断结论是否得到充分支持仍需读者复核。大文件、长文选段和同义词召回有局限。
- 目前只索引 Markdown。PDF、图片、录音、聊天记录导入和模型微调均未内置。

## 自行验证与参与

```bash
python3 -IB -m unittest discover -s tests -v
python3 -IB scripts/check-demo.py --with-model
```

第一行使用临时模拟库。第二行实际调用本机模型，在摄影示例的临时副本中验证回答、追问、引文和草稿写入。提交问题前请用虚构笔记复现，避免附上真实笔记、机器路径或账号信息。

[MIT 许可证](LICENSE)覆盖本仓库的代码与文档。模型权重、Ollama、Obsidian 各自遵循原项目的许可，均未随仓库分发。本项目为独立社区工具。
