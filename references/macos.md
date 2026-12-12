# macOS setup and authorized access

## Install

From the skill checkout:

```bash
bash setup.sh
```

Existing installations can keep their original `wechat-decrypt` skill directory. New installations use `wechat-data-export`.

Setup creates `.venv`, installs dependencies, safely links the checkout at `$HOME/.agents/skills/wechat-data-export`, migrates missing private files from the legacy `$HOME/.codex/skills/wechat-decrypt` copy, and registers the `wechat` stdio MCP server with Codex. It never overwrites a private file.

Ordinary setup omits the sizeable voice stack. Install it only for transcription with `bash setup.sh --with-voice`; this does not download the model.

If the user-skill path already points to another checkout, ordinary setup stops. Inspect that checkout, then explicitly switch with `bash setup.sh --upgrade`; setup moves the previous path to a timestamped backup before linking the current checkout. A failed private-state migration restores the prior link.

Run the diagnostic with the venv Python. Missing authorization blocks database access.

```bash
.venv/bin/python scripts/common/doctor.py --json
```

## Authorized access

Use your own approved data. If there are multiple accounts, set `WECHAT_ACCOUNT` to the exact account directory name and restart the service. Stop on a missing account, missing access or an ambiguous match. Keep platform protections enabled. For supported recovery methods use official account recovery, backup or migration options.

## Troubleshooting

- If the diagnostic cannot find SQLCipher, check `PATH` or set `WECHAT_SQLCIPHER_PATH` to the installed executable.
- If a database is missing, check that the selected account has local history on this Mac and that `WECHAT_ACCOUNT` matches its directory name.

See [data handling](../SECURITY.md) before sharing diagnostics.
