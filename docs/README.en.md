# Obsidian Local QA

A macOS app and a Python CLI for asking questions about your local Markdown notes. Expand a numbered source to inspect the original passage, file and starting line. The interface and prompts are in Chinese.

[中文首页](../README.md) · [Build guide in Chinese](build-from-zero.md) · [Data handling](privacy.md)

![Illustrative answer using synthetic photography notes](preview.png)

## Quick start

With Python 3.11+ you can search the bundled example without downloading a model. Run these commands from the project root.

```bash
python3 -IB scripts/check-demo.py
python3 -IB src/cli.py --vault examples/demo-vault search "曝光三角"
```

To generate answers, install [Ollama](https://ollama.com/download) 0.40.25 or later and start it. The default [Muse Glimmer 1.5](https://ollama.com/library/muse-glimmer-1.5) download is roughly 19 GB. Ollama recommends 32 GB of memory on a Mac. Use `NOTES_MODEL` for a different locally installed chat model with structured output support.

```bash
ollama pull muse-glimmer-1.5
python3 -IB src/cli.py doctor
python3 -IB scripts/check-demo.py --with-model
python3 -IB src/cli.py --vault examples/demo-vault chat
```

On macOS 14+ with Xcode Command Line Tools installed, build the desktop app locally.

```bash
bash scripts/build-mac.sh
open "build/笔记问答.app"
```

Select the sample folder first. Try `快门和光圈有什么关系？` (How do shutter speed and aperture interact?). Use **接着问** for a follow-up and **展开原文** to inspect the evidence. **切换库** changes the folder. **存为草稿** creates a new draft in `synthesis/` after confirmation.

## Boundaries

- Tested on an Apple Silicon Mac. The CLI needs POSIX directory descriptor support. No Python package installation is required.
- Indexing runs in memory. Standard Markdown files within the chosen folder are readable by default. Hidden paths, sensitive directory names, links, oversized files and control files are excluded. Set `NOTES_EXCLUDE` to additional colon-separated folder names before building. Keep sensitive material in a separate vault.
- The client starts its own loopback-only Ollama service with cloud features disabled. Setup downloads need network access. Your operating system, terminal, other applications and vault sync can independently retain data.
- A passage match tells you where the cited text came from. Check whether it supports the generated interpretation. This project does not train model weights.
- [MIT](../LICENSE) covers this repository. Third-party applications and models have their own terms.
