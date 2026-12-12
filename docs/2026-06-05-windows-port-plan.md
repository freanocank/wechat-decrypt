# WeChat Data Export — Windows 移植 实现计划

[移植设计](2026-06-05-windows-port-design.md) · 2026-06-05

## 实现顺序

1. 用临时 SQLite 文件建立测试库，包含 `Name2Id`、消息表、语音表和联系人表。测试数据包含一条文字和一条语音。
2. 用 `tests/test_config.py` 验证 macOS 和 Windows 的后端选择，并在测试后恢复平台配置。
3. 在 `db.py` 同步实现查询接口和镜像目录选择。分开改时，查询测试会先在目录查找阶段失败。
4. 在 `scripts/common/transcribe_db.py` 按平台选择语音转写后端。通过模拟模块测试，不需要下载模型。

## 当时的查询回归用例

以下是最初计划中的三个测试，分别验证字典形式的行、单列查询和会话表名映射。当前版本见 [test_db_backend.py](../tests/test_db_backend.py) 和 [conftest.py](../tests/conftest.py)。

```python
import os


def test_query_reads_plaintext(win_backend):
    import db
    data_dir = db.find_data_dir()
    msg_db = os.path.join(data_dir, "message", "message_0.db")
    rows = db.query(msg_db, "SELECT user_name FROM Name2Id;")
    assert rows == [{"user_name": "wxid_friend001"}]


def test_query_raw_single_column(win_backend):
    import db
    data_dir = db.find_data_dir()
    msg_db = os.path.join(data_dir, "message", "message_0.db")
    names = db.query_raw(msg_db, "SELECT name FROM sqlite_master WHERE type='table';")
    assert "Name2Id" in names


def test_get_name2id_maps_table_to_wxid(win_backend):
    import db
    from conftest import SAMPLE_TABLE
    mapping = db.get_name2id()
    assert mapping.get(SAMPLE_TABLE) == "wxid_friend001"
```

## 语音后端的测试

下面的模拟用例验证两个后端都能返回相同的字符串。当前版本见 [test_transcribe_backend.py](../tests/test_transcribe_backend.py)。

```python
import sys
import types


def test_macos_uses_mlx(monkeypatch):
    import transcribe_db
    monkeypatch.setattr(transcribe_db, "IS_MACOS", True)
    called = {}
    fake = types.ModuleType("mlx_whisper")
    fake.transcribe = lambda wav, path_or_hf_repo, language: called.update({"mlx": True}) or {"text": "你好"}
    monkeypatch.setitem(sys.modules, "mlx_whisper", fake)
    assert transcribe_db._transcribe_wav("/tmp/x.wav") == "你好"
    assert called.get("mlx") is True


def test_windows_uses_faster_whisper(monkeypatch):
    import transcribe_db
    monkeypatch.setattr(transcribe_db, "IS_MACOS", False)
    monkeypatch.setattr(transcribe_db, "_fw_model", None, raising=False)

    class _Seg:
        def __init__(self, t): self.text = t

    class _Model:
        def __init__(self, *a, **k): pass
        def transcribe(self, wav, language): return ([_Seg("你"), _Seg("好")], None)

    fake = types.ModuleType("faster_whisper")
    fake.WhisperModel = _Model
    monkeypatch.setitem(sys.modules, "faster_whisper", fake)
    assert transcribe_db._transcribe_wav("/tmp/x.wav") == "你好"
```

## 2026-06-05 实现记录

当时在 macOS 上跑通了前五项开发任务的 13 个测试。后续复查发现两个跨平台差异。

- SQLite 可能把 `server_id` 和 `svr_id` 返回为整数。拼接 ID 或匹配转写缓存前要转换为字符串。
- `faster-whisper` 返回的分段文本可能带前导空格。合并前逐段去除边缘空白。

## 需要在 Windows 单独验证的项目

- 移动数据目录后能否找到选定账号的数据库，错误路径会不会选中其他账号。
- 带中文的联系人名称和消息能否在终端、导出文件中正确显示。
- 本地模型能否实际转写语音，转写结果能否与原消息对应。
