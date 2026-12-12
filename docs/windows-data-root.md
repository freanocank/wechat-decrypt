# Moved Windows data directories

If you moved `xwechat_files` outside Documents, set `WECHAT_DATA_ROOT` to its new location. This directory contains the account folders, each with a `db_storage` directory. Set `WECHAT_ACCOUNT` to the exact folder name of your authorized account.

```powershell
$env:WECHAT_DATA_ROOT = 'D:\WeChat\xwechat_files'
$env:WECHAT_ACCOUNT = 'example_account'
& .\.venv\Scripts\python.exe scripts\common\doctor.py --json
```

Replace both example values with your own. An explicit missing directory or account stops the lookup. The tool will not search for a substitute in Documents.

For an existing plaintext mirror, use `WECHAT_DECRYPTED_DIR` to select the real parent of its account folders. This enables read-only queries and disables refresh while the override is set. Original media still come from `WECHAT_DATA_ROOT`. See [Windows setup](../references/windows.md).
