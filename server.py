"""WeChat MCP Server —— 可选薄门面，仅转发 query.py 与 mcp_media.py 的核心逻辑。

不要 MCP 也可直接运行 `python scripts/common/query.py <子命令> [--json]`。
语音、图片和接收文件由 mcp_media.py 复用现有只读索引、转写与导出管线。
"""
import os
import sys

from mcp.server.fastmcp import FastMCP, Image

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts", "common"))
import mcp_media  # noqa: E402
import query  # noqa: E402

mcp = FastMCP(
    "wechat",
    instructions=(
        "只读访问用户本机已授权的 WeChat 聊天记录。按请求限制日期和条数，不暴露密钥或明文库；"
        "联系人匹配含糊时让用户选择。支持普通消息、音乐/视频/视频号等分享卡片，以及拍一拍、撤回、"
        "群变更、红包/转账、通话等系统事件。语音转写仅使用本地缓存模型，不自动下载；"
        "图片以 MCP image content 返回；接收文件返回文本提取和私有导出路径。\n"
        "[我] 表示用户自己发的，[对方] 表示联系人发的。"
    ),
)


@mcp.tool()
def wechat_list_chats(limit: int = 100, offset: int = 0) -> str:
    """分页列出微信对话(昵称/备注/wxid)，默认100条。用返回的下一页offset继续。"""
    return query._human("list-page", query.list_chat_page(limit, offset))


@mcp.tool()
def wechat_read_chat(contact: str, limit: int = 50, days: int = 7) -> str:
    """读取与指定联系人的聊天记录。contact=wxid/昵称/备注(模糊匹配)。[我]=用户, [对方]=联系人。"""
    return query._human("read", query.read_chat(contact, limit, days))


@mcp.tool()
def wechat_recent_messages(days: int = 3, limit: int = 100) -> str:
    """最近几天所有对话的消息概览,用于提取待办/行动项。"""
    return query._human("recent", query.recent(days, limit))


@mcp.tool()
def wechat_search_messages(keyword: str, days: int = 30, limit: int = 50) -> str:
    """全文搜索包含关键词的普通消息和系统事件。"""
    return query._human("search", query.search(keyword, days, limit))


@mcp.tool()
def wechat_chat_summary(days: int = 3) -> str:
    """最近聊天的结构化摘要,供分析待办/承诺/计划/待回复。"""
    return query._human("summary", query.summary(days))


@mcp.tool()
def wechat_system_events(event: str = "", days: int = 30, limit: int = 100) -> str:
    """读取拍一拍、撤回、群变更、红包/转账、通话等系统事件。event 可用 pat/recall 等稳定码或中文名称；留空返回全部。"""
    return query._human("events", query.system_events(event, days, limit))


@mcp.tool()
def wechat_transcribe_voice(contact: str, days: int = 7, limit: int = 10) -> str:
    """离线转写指定联系人最近 N 天最多 limit 条语音；无本地模型时明确报错，不下载。默认最近7天10条。"""
    return mcp_media.json_text(mcp_media.voice_transcripts(contact, days, limit))


@mcp.tool()
def wechat_read_images(contact: str, days: int = 7, limit: int = 3) -> list:
    """返回指定联系人最近 N 天最多 limit 条图片消息及实际图片。默认最近7天3条；加密或未下载图片会标明原因。"""
    result = mcp_media.image_messages(contact, days, limit)
    summary = mcp_media.json_text(result["summary"])
    return [summary] + [Image(data=item["data"], format=item["format"]) for item in result["images"]]


@mcp.tool()
def wechat_read_received_file(name: str, limit: int = 8000, file_id: str = "") -> str:
    """按文件名读取接收文件，返回文本和私有 export_path；重名时用返回的 file_id 重试，绝不任意选第一个。"""
    return mcp_media.json_text(mcp_media.read_received_file(name, limit, file_id))


if __name__ == "__main__":
    mcp.run()
