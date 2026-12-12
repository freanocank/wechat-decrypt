# WeChat Data Export Skill — Windows 移植设计

2026-06-05 的设计记录。当前安装与升级方式见 [Windows 指南](../references/windows.md)。

## 目标与范围

在 Windows 上复用已有的会话查询、导出、MCP 和本地语音转写能力。保留 macOS 的读取路径，继续使用同一套命令行接口。

## 组件复用

| 文件 | Windows 移植时的处理 |
|---|---|
| `server.py` | 复用 MCP 工具 |
| `message.py`、`contacts.py` | 复用正文格式化、群发言人和联系人解析 |
| `voice_decode.py` | 复用 SILK 到 WAV 的解码 |
| `export_chat.py` | 复用消息导出和 zstd 解压 |
| `config.py`、`db.py` | 将数据源选择和结果类型差异留在读取层 |
| `transcribe_db.py` | 按平台选择本地转写后端 |

## 读库方案

macOS 使用 SQLCipher 只读查询。Windows 使用 Python 内置的 `sqlite3` 查询本地明文镜像，查询不要求桌面客户端持续运行。代价是镜像占用额外磁盘空间，需要单独管理其访问和保留期限。

两种后端都向上层提供 `query` 和 `query_raw`。SQLCipher 的 CSV 输出是字符串，SQLite 会返回原生数值。跨库关联时要统一消息 ID 类型，尤其是语音转写缓存与聊天导出之间的 ID。

## 语音转写

先用 `pilk` 将 SILK 解码为 WAV，再按平台调用 `mlx-whisper` 或 `faster-whisper`。Windows 虚拟机使用 CPU 时，大模型耗时较长。普通查询和导出不需要安装语音组件。

## 验收范围

分别检查会话和联系人、跨分片消息、附件与转写。模拟语音后端可以验证平台选择，实际模型的识别能力需要独立测试。参见[实现计划和测试记录](2026-06-05-windows-port-plan.md)。
