# WeChat Data Export

[![tests](https://github.com/freanocank/wechat-data-export/actions/workflows/tests.yml/badge.svg)](https://github.com/freanocank/wechat-data-export/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)

[English](README.md) | 中文

在 macOS 和 Windows 本机检索、转写和导出本人有权访问的微信 4.x 聊天记录。可选择图片和视频嵌入离线 HTML。支持独立命令行、[Codex Skill](https://developers.openai.com/codex/skills) 和可选的 [MCP 服务](https://developers.openai.com/codex/mcp)。

本项目由第三方独立维护，与腾讯无隶属关系。代码包含本地数据库解密和客户端密钥读取组件。详见[安全与授权说明](SECURITY.md)。

技能标识为 `wechat-data-export`，MCP 服务名仍为 `wechat`。已有安装可继续使用原来的 `wechat-decrypt` 目录。

## 能力

- 列出会话，解析备注、昵称、微信号和群名。
- 跨多个数据库分片读取、搜索、总结和统计消息。
- 识别拍一拍、撤回、群/好友变更、红包、转账、通话、置顶及未知系统事件。
- 解析音乐、视频链接、视频号/直播、小程序、文件、引用及未知分享卡片，保留标题、描述、来源和 URL。
- 名片显示昵称，位置显示地名和地址，通话显示状态。语音、视频和表情有对应信息时显示时长或说明。合并转发可展开首层文字、图片、语音、视频、链接、位置和文件。
- 按联系人和日期范围完整导出，不设人为条数上限。
- 用 Whisper 转写所选账号各个媒体分库中已下载的 SILK 和 OPUS_RAW 语音。处理 OPUS_RAW 需要 FFmpeg。
- 自检安装状态，但不暴露 raw key。

```text
macOS:  微信加密库 ── raw key ── SQLCipher 只读 ───────┐
                                                       ├─ query.py ── CLI / MCP
Windows: 微信加密库 ── raw key ── 私有明文镜像只读 ──┘             └─ 导出 / 语音
```

## 快速开始

克隆仓库后，在仓库根目录运行安装脚本。

### macOS

```bash
bash setup.sh
.venv/bin/python scripts/common/doctor.py --json
```

安装脚本会创建隔离的 `.venv`、安装 SQLCipher 与 Python 依赖、把当前仓库链接到 `$HOME/.agents/skills/wechat-data-export`，并向 Codex 注册 `wechat` stdio MCP。旧 `$HOME/.codex/skills/wechat-decrypt` 中缺失的密钥和本地缓存会被迁移，但绝不覆盖当前文件。如果用户 Skill 已指向其他仓库，先检查旧目录，再执行 `bash setup.sh --upgrade`；旧路径会保留为带时间戳的备份。

macOS 上的 `doctor.py` 会逐一检查所选账号的消息和媒体分库，并列出无法读取的文件名。

普通安装保持轻量。仅在需要本地语音转写时执行 `bash setup.sh --with-voice`；它会安装较大的 ML 运行库，但不会下载约 3 GB 的模型。

多账号需指定 `WECHAT_ACCOUNT`，请参阅 [macOS 指南](references/macos.md)。

### Windows

运行 `powershell -File setup.ps1` 安装。将 `WECHAT_ACCOUNT` 设为目标账号目录名，再运行 `.venv\Scripts\python.exe scripts\common\doctor.py --json` 自检。

如果 Skill 已指向另一份代码，核对旧路径后可用 `powershell -File setup.ps1 -Upgrade` 切换。旧镜像保留在原处，可通过 `WECHAT_DECRYPTED_DIR` 只读查询。详见 [Windows 指南](references/windows.md)和[移动数据目录](docs/windows-data-root.md)。

语音组件按需通过 `powershell -File setup.ps1 -WithVoice` 安装。查询与普通导出不依赖语音组件。

## 查询

Agent 调用建议使用 `--json`；人工调试可省略。

```bash
.venv/bin/python scripts/common/query.py list --json
.venv/bin/python scripts/common/query.py list --limit 100 --offset 0 --json
.venv/bin/python scripts/common/query.py read "张三" -d 7 -n 50 --json
.venv/bin/python scripts/common/query.py search "截止时间" -d 30 -n 50 --json
.venv/bin/python scripts/common/query.py recent -d 3 -n 100 --json
.venv/bin/python scripts/common/query.py summary -d 3 --json
.venv/bin/python scripts/common/query.py events -e 拍一拍 -d 30 -n 100 --json
```

稳定事件码包括 `pat`、`recall`、`group_join`、`group_remove`、`group_leave`、`group_rename`、`group_notice`、`group_admin`、`group_owner`、`group_disband`、`friend_added`、`red_packet`、`payment`、`call`、`chat_pinned` 和 `system`；也可直接使用中文标签筛选。

类型 49 分享卡片会在读取、搜索、摘要、统计和导出中统一解析。JSON 输出额外包含 `app` 字段，提供稳定类型、标题、描述、来源、URL 及音乐/视频号/小程序等专属元数据；未知子类型保留通用卡片字段，原始本地载荷仍可搜索。

搜索会分批解码全部压缩正文及类型 49 候选，不再受“最近若干条卡片”的固定窗口限制，也不会建立持久化明文搜索索引。

可选的 MCP 服务提供 9 个工具。

| 工具 | 用途 |
|---|---|
| `wechat_list_chats` | 默认每页 100 个会话，通过 `offset` 继续读取 |
| `wechat_read_chat` | 读取联系人或群聊 |
| `wechat_search_messages` | 全文搜索 |
| `wechat_recent_messages` | 查看最近动态 |
| `wechat_chat_summary` | 提供结构化近期聊天上下文 |
| `wechat_system_events` | 拍一拍、撤回、群/好友变更、红包、转账、通话、置顶及未知事件 |
| `wechat_read_images` | 查看指定会话最近的图片，默认 7 天内 3 条，最多 10 条。支持视觉的客户端可直接分析图片 |
| `wechat_transcribe_voice` | 读取指定会话的本地语音转写，默认 7 天内 10 条，最多 20 条。不自动下载模型 |
| `wechat_read_received_file` | 按文件名在当前账号的接收目录中提取正文。重名时用 `file_id` 选择，按需用 `export=true` 另存副本 |

例如，问“项目群最近三张截图里有什么报错？”时，工具将图片和消息时间发给客户端，不生成聊天归档。要长期保存文字、图片和视频，可用下面的单文件 HTML 导出。缺失、仍加密或不支持的图片会返回状态。接收文件按账号查找，不能仅凭文件名判断发件人。图片、文字和转写可能进入客户端日志或云端模型。详见[媒体工具与依赖](references/export-transcription.md#mcp-media-tools)。

## 导出与语音

普通文本读取保留完整正文与换行。查询天数必须是正整数，结果条数接受 1–2000。
联系人名称匹配多人时会返回候选列表，需要用具体 wxid 选择后再读取或导出。

Windows 用户若移动过数据目录，可把 `WECHAT_DATA_ROOT` 设为 `xwechat_files` 目录；
提取、解密及附件查找会使用这个位置。解密会纳入 WAL 中已提交的页面，并在替换旧结果前
逐页验证加密数据；捕获期间源文件变化时，请在微信空闲后重试。详见 [Windows 指南](references/windows.md)。

附件导出会在 `docs/`、`videos/` 和 `images/` 中保留相对目录，避免同名文件覆盖。
Windows 附件从原始账号目录读取。聊天导出加 `--with-media` 可生成逐消息图片清单和本地链接：
TXT 显示相对路径，`.md` 和 `.html` 可预览支持的本地图片。安装 FFmpeg 后还可以将兼容的静态 WXGF 图片导出为 PNG 预览。缺失或仍加密的图片会标注状态。
详见 [媒体清单指南](docs/media-manifest-proposal.md)。

```bash
.venv/bin/python scripts/common/export_chat.py "张三" --year 2026 -o ~/Desktop/zhangsan-2026.txt
.venv/bin/python scripts/common/export_chat.py "张三" --start 2026-01-01 --end 2026-06-30
.venv/bin/python scripts/common/export_chat.py "张三" --year 2026 --with-media --no-transcribe -o zhangsan.html
.venv/bin/python scripts/common/export_chat.py "项目群" --start 2026-12-11 --end 2026-12-12 --format rich-html --no-transcribe -o chat.html
.venv/bin/python scripts/common/export_chat.py "项目群" --start 2026-12-11 --end 2026-12-12 --media all --media-sender "陈宁" --media-max-mb 20 --single-file --no-transcribe -o review.html
```

`rich-html` 按日期分组，区分当前回复和引用原文。用 `--media images`、`videos` 或 `all` 选择本地可确认的图片、视频或两者。加 `--single-file` 把选中原件嵌入一个 HTML，视频点开播放。省略时需带上资源目录和清单。按发送者、日期、消息或附件 ID、单个文件大小筛选媒体时，聊天文字全部保留。

先用 `--format json -o chat.json` 查看附件 ID。可通过 `--media-map` 手动指定已保存的原件，包括合并转发首层的图片和视频。仅给映射时只导出列出的文件，另加 `--media all` 会自动匹配其他直接发送的媒体。没有匹配到、加密或无法读取的原件会保留占位。详见[选择图片和视频](references/export-transcription.md#choose-pictures-and-videos)。

平台对应的 Whisper large-v3 模型已缓存时，语音默认自动转写；模型不在时，普通导出保留 `[Audio]`，不会自行下载。只有确认约 3 GB 的首次下载后才使用 `--transcribe`；用 `--no-transcribe` 可明确关闭。详见 [导出与转写指南](references/export-transcription.md)。

## 安全模型

- 查询后端始终只读打开数据库；SQLite 额外启用 `query_only`。
- Raw key 会校验格式、以私有权限保存、被 Git 忽略，提取器和自检均不回显。
- 明文数据库、导出、派生密钥缓存和语音缓存尽可能使用私有权限。
- 语音在本地转写。MCP 返回值可能进入宿主日志或云端模型。默认启用全部工具，在服务环境中设置 `WECHAT_MCP_MODE=off` 并重启服务可关闭这些工具。
- 严禁提交 `key.txt`、`key_windows.txt`、`decrypted/`、`all_keys.json`、`contacts.json`、`voice_cache.json`。

## 开发

单元测试使用合成数据库，不读取个人微信数据。Windows 提取器测试还会用 Node.js 22 或更新版本，在合成内存上执行内嵌 JavaScript。测试依赖安装命令：`python3 -m pip install pytest pycryptodome 'mcp[cli]>=1.30.0,<2'`。

```bash
python3 -m pytest -q
python3 -m compileall -q appmsg.py config.py contacts.py crypto.py db.py message.py server.py scripts/common scripts/windows
bash -n setup.sh scripts/macos/extract_key.sh
.venv/bin/python -c "import asyncio, server; assert len(asyncio.run(server.mcp.list_tools())) == 9"
```

真实数据检查见 [e2e/README.md](e2e/README.md)。Skill 入口是 [SKILL.md](SKILL.md)；平台和导出细节放在 `references/`，减少 Agent 默认上下文。

## 贡献与致谢

感谢所有[代码贡献者](https://github.com/freanocank/wechat-data-export/graphs/contributors)，也感谢报告问题、提出建议和参与测试的朋友。每当我们合并或部分采纳外部 PR，都会在这里注明作者、具体贡献和原始 PR 链接。

- [@Allen-CDA](https://github.com/Allen-CDA) 定位了 Windows 微信 4.1.12.55 的密钥提取问题，并就多个 SHA-512 入口的处理和进程识别提出改进建议（[Issue #1](https://github.com/freanocank/wechat-data-export/issues/1)）。
- [@Lee-Juntong](https://github.com/Lee-Juntong) 修复了消息正文被截断的问题，改进了查询参数校验、流式读取和会话列表分页（[PR #7](https://github.com/freanocank/wechat-data-export/pull/7)、[PR #8](https://github.com/freanocank/wechat-data-export/pull/8)、[PR #12](https://github.com/freanocank/wechat-data-export/pull/12)、[PR #14](https://github.com/freanocank/wechat-data-export/pull/14)），还改进了 Windows 端的自定义数据目录和附件定位，增加了 SQLCipher 逐页认证及已提交 WAL 快照支持（[PR #9](https://github.com/freanocank/wechat-data-export/pull/9)、[PR #10](https://github.com/freanocank/wechat-data-export/pull/10)、[PR #11](https://github.com/freanocank/wechat-data-export/pull/11)、[PR #13](https://github.com/freanocank/wechat-data-export/pull/13)）。
- [@ShiTan-677](https://github.com/ShiTan-677) 修正了不同数据库分片中的发送者识别，增加了联系人唯一匹配检查，并防止同名附件在导出时相互覆盖（[PR #3](https://github.com/freanocank/wechat-data-export/pull/3)、[PR #4](https://github.com/freanocank/wechat-data-export/pull/4)、[PR #5](https://github.com/freanocank/wechat-data-export/pull/5)），并提出按消息记录本地媒体清单、在导出的聊天记录中关联图片的方案（[Issue #6](https://github.com/freanocank/wechat-data-export/issues/6)）。
- [@zeweihan](https://github.com/zeweihan) 在 [PR #21](https://github.com/freanocank/wechat-data-export/pull/21) 中贡献了 MCP 图片读取、语音转写和接收文件读取工具。合入的功能还包括 OPUS_RAW 语音支持、静态 WXGF 图片预览、逐个分库自检和相关测试。

## License

MIT
