# Windows setup and authorized access

## Install

From PowerShell in the skill checkout:

```powershell
powershell -File setup.ps1
```

Existing installations can keep their original `wechat-decrypt` skill directory. New installations use `wechat-data-export`.

Setup creates `.venv`, installs dependencies, safely creates a junction at `$HOME\.agents\skills\wechat-data-export`, migrates missing private files from the legacy `$HOME\.codex\skills\wechat-decrypt` copy, and registers the `wechat` stdio MCP server with Codex. It never overwrites a private file or duplicates an existing plaintext mirror.

Ordinary setup omits the sizeable voice stack. Install it only for transcription with `powershell -File setup.ps1 -WithVoice`; this does not download the model.

Windows dependencies are defined in `requirements-windows.txt`. Python 3.10 uses Frida 17.2.17 because Frida 17.17.0 imports `typing.NotRequired`, which is unavailable in Python 3.10. Python 3.11+ uses the current Frida 17.x line.

If the user-skill path already points to another checkout, ordinary setup stops. Inspect it, then explicitly switch with `powershell -File setup.ps1 -Upgrade`; setup retains the old path as a timestamped backup and leaves previous mirrors in place. A failed private-state migration restores the prior junction.

```powershell
$Python = ".\.venv\Scripts\python.exe"
& $Python scripts\common\doctor.py --json
```

## Account scope

Set `WECHAT_ACCOUNT` to the exact name of the authorized account directory. It is required for multiple accounts and all Windows refresh operations. If a named account is missing, stop. Do not select another by activity or recency.

- `WECHAT_DATA_ROOT` is the local `xwechat_files` directory containing account folders. It defaults to the current user's Documents directory.
- `WECHAT_DECRYPTED_DIR` selects the real directory containing the existing mirror's account folders. It is a read-only override. Refresh is disabled when it is set. Without it, the default mirror is the installation's `decrypted` directory.
- Legacy mirrors and their backups remain in place. For an old junction, verify the real location and owner first and select the real mirror root explicitly. Do not redirect an account to a different profile.
- Live access requires the same Windows identity and interactive session without elevation. If verification fails, stop. Windows identity cannot establish business authorization or distinguish app accounts shared under one Windows user.

## Troubleshooting

- If the diagnostic cannot find message databases, check the selected account and the mirror location. The expected layout is `<mirror>\<account>\db_storage\message\message_0.db`.
- If messages are visible but the original attachments are missing, check [moved data directories](../docs/windows-data-root.md). The mirror and original media use separate roots.

Restart the service after changing the account or environment. See [data handling](../SECURITY.md) before sharing diagnostics.
