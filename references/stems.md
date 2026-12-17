# 本地分轨与逐轨分析

## 本机工具和当前支持

先检查本机环境。该命令只读取应用、命令行和模型目录：

```sh
python3 scripts/stems.py --list-tools
```

“可离线调用”表示程序和模型均存在，可以直接调用。桌面软件由技能的计算机控制工具在界面中操作，不从 Python 脚本直接调用。桌面软件的版本只用于说明它是否具有相应功能；枚举到 App 不等于已经验证可用的脚本接口。

| 工具 | 本机检测结果 | 本地分离能力与限制 |
|---|---|---|
| Demucs | 4.1.0 和 HTDemucs 缓存已在本机实测 | 默认离线四轨后端，不下载模型。需要本地模型、FFmpeg 和 Demucs Python 环境 |
| Ableton Live | Live 12.3.5 Suite 已安装 | 官方说明支持四轨分离。独立工程中的界面操作和导出尚未实测 |
| Logic Pro | 11.1.1 已安装 | 功能说明包括 Stem Splitter；独立工程中的界面操作和导出尚未实测。11.2 起增加独立吉他、钢琴分离 |
| FL Studio | 20.8.4.2072 已安装 | 21.2 引入 Extract Stems，当前版本不具备该内置功能 |
| RipX | 6.0.2 已安装 | 程序帮助文档说明可以逐层导出音频。分层自动化尚未操作验证 |
| iZotope RX | RX 11.2.0 已安装 | 软件提供 Music Rebalance 和音频导出；本机界面操作尚未实测，也没有已验证的无人值守入口 |
| UVR5 | 未找到本地程序或模型 | 安装之后需重新检测。当前没有可用 CLI |

官方功能依据：[Ableton Stem Separation FAQ](https://help.ableton.com/hc/en-us/articles/23730994755996-Stem-Separation-in-Ableton-Live-FAQ)、[Apple Logic Pro 11 发布记录](https://support.apple.com/en-us/126835)、[FL Studio 21.2 发行说明](https://ww2.image-line.com/fl-studio-learning/fl-studio-online-manual/html/basics_new_21.htm)。

## 命令

### 自动分轨

```sh
python3 scripts/stems.py /path/to/song.wav --out /path/to/new/song-stems
```

工具优先使用本地 HTDemucs，依次尝试自动设备和 CPU，并将完整报告写到新目录的 manifest.json。输出包括 drums、bass、other、vocals 四条 WAV。结果通过 FFprobe、文件存在、音频可读和时长检查后才交给分析器。输出目录存在时程序拒绝覆盖。

清单显式记录运行的后端、模型、设备尝试、源文件、时长和分轨位置。默认设置 HF_HUB_OFFLINE，缺少本地模型时直接报告错误，避免悄悄发起下载。

### 既有分轨

```sh
python3 scripts/stems.py --existing vocals.wav drums.wav bass.wav piano.wav \
  --out /path/to/new/song-stems
```

脚本按文件名认出声部，用原有文件的绝对路径建立清单，不移动或复制音频。分轨时长误差超过 0.1 秒时停止，先修正导出起点或尾部，再运行分析。

### 逐轨分析和 MIDI

```sh
python3 scripts/music_analysis.py /path/to/song-stems/manifest.json \
  --out /path/to/new/song-analysis
```

分析目录含全曲多轨 MIDI、逐声部 MIDI、逐音符 JSON、analysis.json、四秒编排窗口和中文报告。分析器还记录频谱重心和频谱滚降，作为每轨音色参考。四秒窗口汇总活跃声部、音量、音符数、音高类和推测和弦。程序会优先使用当前 Python。当前 Python 没有 NumPy 时，会尝试改用已发现的 Demucs Python 环境。FFmpeg 负责统一解码和读取时长。

若导入的分轨清单没有原曲路径，运行分析时加 `--original /path/to/song.wav`，报告就会比较原曲与分轨叠加结果。没有提供原曲时，报告会明确说明无法完成这项对照。

音乐分析生成音符候选，不会把音频估计说成原始工程数据。每个 MIDI 中的机器生成事件都属于估算，逐音符 JSON 的 estimated 字段会标明推测项。低相对强度的时间区间单独列出优先复核。和弦名与速度都只是候选，速度同时列出可能的半速或双倍速度。最终听写需要回听原曲、各声部和 MIDI 试听。

## 桌面软件和错误回退

用户指定桌面软件、Demucs 没有本地模型或 Demucs 结果缺少目标声部时，先用 --list-tools 选择确实安装且支持所需功能的软件，再调用当前宿主提供的计算机控制工具。仅在独立的新工程中导入原曲副本，运行软件自带分离，并把输出导出到新的临时目录。禁止接管、修改、保存或关闭用户现有工程。导出的分轨通过时长和音频检查后，用 --existing 建立统一清单并进入分析流程。计算机控制工具不可用、软件操作失败或版本不支持时，明确说明原因并继续总混听写或请用户导出。

- 本地程序缺失时，继续现有总混听写，不报告分轨成功。
- 找不到模型或分离异常时，显示程序错误和运行日志。CPU 重试失败后停止，不自动安装或联网。
- 如果已安装的 DAW、RipX 或 RX 只有界面支持，用计算机控制工具在独立工程导出，再用 --existing 导入。
- 用户指定后端不可用时报告限制。当前自动分轨入口只实现 Demucs，不虚报 UVR、Live、Logic、FL、RipX 或 RX 可脚本调用。
- 出现串音、缺音、失真或合并分轨与原曲差异明显时，将分轨只作为辅助证据，回到总混、视频或其他重复段落判断。
- 保留输入路径和原文件。脚本新建输出，不修改或覆盖用户工程。
