# Export and voice transcription

Read this file for chat exports, local workflow handoffs, or voice transcription.

## Privacy and scope

Export only the requested contact and date range. If matching returns multiple plausible contacts, stop and ask the user to select one. Output files and voice caches contain private conversation data; keep them local and do not attach or upload them unless the user explicitly requests that destination.

## MCP media tools

Use these tools for a small, authorized request. All three follow `WECHAT_MCP_MODE` and the selected account. Results may enter client logs or remote models. A client with vision support can inspect the actual returned images. Ask for the intended conversation or file if a search returns candidates.

| Call | Returned content |
|---|---|
| `wechat_read_images(contact, days=7, limit=3)` | A JSON summary followed by at most one local image per message. The zero-based `images[].index` identifies the corresponding image block after the summary. Up to 10 messages, 10 MiB per image, 25 MiB total. |
| `wechat_transcribe_voice(contact, days=7, limit=10)` | The newest matching voice messages, oldest first, up to 20. Returns the time, direction, transcription or availability status. Uses the existing account cache. |
| `wechat_read_received_file(name, limit=8000, file_id="", export=false)` | Text from one file in the account’s `msg/file` tree, up to 20,000 characters and 100 MiB input. Prefer a complete filename. Resolve duplicates with the returned folder, size and `file_id`. |

The image tool reads indexed JPEG, PNG, GIF and WebP. A local FFmpeg with HEVC support can preview compatible static WXGF images.

When an indexed attachment is missing or encrypted, MCP can also return a readable local WeChat preview. This requires a matching message, a unique resource, and the exact conversation, local ID and timestamp. A preview is identified by `images[].source` (`image_cache_hd` or `image_cache_mid`). It may differ in quality from the original. A partial download can report `incomplete_cache_image`. The tool does not decrypt encrypted images.

Only use `include_index_only=true` when explicitly asked to include index records missing from message history. These carry `message_row_missing` and an unknown direction. Missing or encrypted files provide a status. Use the archive workflow for manual file mapping and videos.

For new transcripts, install the platform voice dependencies described below. MCP uses a locally cached large-v3 model or a cached MLX large-v3-turbo on macOS. A partial cache or missing backend leaves uncached messages unavailable. OPUS_RAW requires FFmpeg on PATH. SILK needs `pilk`.

Plain text and CSV work without document packages. To enable Excel, Word and text PDFs, run `"$PYTHON" -m pip install openpyxl xlrd python-docx pypdf defusedxml` in the service environment. Scanned pages and images may need visual review. Parsing uses a temporary copy. To retain a private copy, set `export=true` and use the returned `export_path`. The server chooses a fresh directory under `wechat_media/mcp/` or `WECHAT_MCP_EXPORT_DIR`. Remove retained copies when finished. A filename match alone does not identify a conversation or sender.

## Export

```bash
"$PYTHON" "$SKILL_DIR/scripts/common/export_chat.py" CONTACT --year 2026 -o /path/to/chat.txt
"$PYTHON" "$SKILL_DIR/scripts/common/export_chat.py" CONTACT --start 2026-01-01 --end 2026-06-30 -o /path/to/chat.txt
```

Omitting dates exports all available history. The exporter merges message shards, orders messages chronologically, and writes the output with private permissions.

## Image manifest and transcript links

Add `--with-media` to associate image messages with the local resource index and
export only images belonging to the selected conversation and date window:

```bash
"$PYTHON" "$SKILL_DIR/scripts/common/export_chat.py" CONTACT --year 2026 --with-media --no-transcribe -o /path/to/chat.html
```

This creates `chat.html`, `chat.media.json` and a fresh `chat.assets-<export-id>/`
directory named in the manifest's `assets_directory` field. Repeated exports keep
their assets separate, so a new date window does not inherit older images. TXT shows relative
paths, Markdown and HTML preview supported plaintext images. Format is inferred
from `.md`/`.html` or selected with `--format txt|markdown|html`. Keep the three
outputs together when moving them. The manifest explicitly distinguishes resolved,
missing and encrypted/unsupported images. With local FFmpeg and HEVC support,
`--with-media` converts compatible static WXGF attachments to PNG previews.
The source file stays unchanged. Encrypted originals remain marked as unsupported.
The initial adapter covers images; video/file/voice messages keep their existing
export behavior. See [the format and supported index profile](../docs/media-manifest-proposal.md).

## Choose pictures and videos

```bash
"$PYTHON" "$SKILL_DIR/scripts/common/export_chat.py" GROUP --start 2026-12-10 --end 2026-12-12 \
  --media all --single-file --media-max-mb 20 --media-sender "陈宁" --no-transcribe -o review.html
"$PYTHON" "$SKILL_DIR/scripts/common/export_chat.py" GROUP --start 2026-12-10 --end 2026-12-12 \
  --media videos --media-start 2026-12-11 --media-end 2026-12-11 --no-transcribe -o recordings.html
```

The message window is set by `--start` and `--end`. Media options preserve the full conversation text and message order within that window. These options enable the rich layout for HTML and also work with structured JSON, except for `--single-file`.

| Option | Effect |
|---|---|
| `--media none`, `images`, `videos` or `all` | No assets, automatic image matching, automatic video matching or both. Omit this option when supplying only a list of manually selected files. |
| `--media-sender` | Exact display name or sender ID from the structured JSON. Repeat for alternatives. |
| `--media-id` | Message ID or individual attachment ID from the structured JSON. Repeat for alternatives. |
| `--media-start`, `--media-end` | Local calendar dates, inclusive. For forwarded items the date and sender belong to the outer message. Choose an individual item by attachment ID. |
| `--media-max-mb` | Upper bound per original file, in MiB. The filters apply together. |
| `--single-file` | HTML only. Streams the selected files into the HTML as data URLs. Temporary copies are removed. Move just the HTML. |

Automatic matching covers direct image messages using the existing local index and direct videos using readable MP4 or WebM files under the current account's local video folder. Candidates require a matching name or byte count and a verified content digest from the message. No remote downloads, encrypted originals or guesses based only on time. Use a saved copy if the local index, checksum or original is unavailable.

Single-file HTML holds the actual bytes. Base64 adds about a third to their size. Prefer linked assets or narrow the filters for large collections. A video uses native browser controls without autoplay or transcoding. Playback depends on codec support. Keep the page private unless the recipient should receive the files and the full transcript.

## Rich HTML and structured JSON

For an offline reading copy, use `--format rich-html`. It groups messages by date, marks message types and durations, and separates quotes and immediate merged-forward entries from the sender's own text. The existing `--format html` and `.html` shortcuts still use the compact layout unless media selection, a map or single-file output is requested.

```bash
"$PYTHON" "$SKILL_DIR/scripts/common/export_chat.py" GROUP --start 2026-12-11 --end 2026-12-12 --no-transcribe --format rich-html -o ./chat.html
```

The read and export paths now recognize contact display names, location names and addresses, call status, voice and video durations, and explicit sticker descriptions. JSON `details` holds available fields such as `nickname`, `name`, `address`, `status`, `description` and `duration_ms`. Audio `body` remains reserved for a transcript. File cards can include `file_name`, `file_size` in bytes and `file_ext`. Unknown or incomplete media stays labeled. These fields describe the message. They do not fetch or embed the original audio, video, sticker or file.

Quoted media uses a short label and any available display text. The first level of a merged chat can contain text, images, voice, video, links, locations and files. Unsupported items keep their position, so image slot IDs remain stable. Keep source text and participant names private when sharing an export.

Set `--format json` with an explicit `.json` output for structured records. Use `--media-map` with JSON, HTML or rich HTML to include pictures or videos saved from the client. A map alone includes only explicitly mapped files. Combining it with `--media` also searches the local account for unmapped direct messages of the selected types. Mapped files take priority. The original `--with-media` workflow remains separate.

```bash
"$PYTHON" "$SKILL_DIR/scripts/common/export_chat.py" GROUP --start 2026-11-24 --end 2026-11-24 --no-transcribe --format json -o ./chat.json
"$PYTHON" "$SKILL_DIR/scripts/common/export_chat.py" GROUP --start 2026-11-24 --end 2026-11-24 --no-transcribe --format html --media-map ./image-map.json -o ./chat.html
```

JSON includes the conversation, the inclusive start and exclusive end, and each message's ID, timestamp with timezone offset, sender, type, full decoded text, and attachment slots. Replies keep the current `body` and the original `quote` separate. Recognized merged-forward records include their original display time and sender label where available. IDs recur across exports of the same account and conversation. Messages with no server ID use a shard and local ID fallback, so those IDs may change after moving a message to a different shard. The JSON does not include the raw source IDs as metadata or the original database paths.

The exporter assigns attachment IDs to direct images and videos, supported media file cards and identifiable images and videos in the first level of merged forwards. Use `messages[].attachments[].record_index` to identify forwarded items. Export JSON first, then map each selected attachment ID to its saved file. Relative paths start at the mapping file's directory.

```json
{
  "attachment_IMAGE_ID_FROM_JSON": "saved/report.png",
  "attachment_VIDEO_ID_FROM_JSON": "saved/review.mp4"
}
```

The exporter checks the signature of each selected file against its attachment kind. Supported images are JPEG, PNG, GIF and WebP. Supported video containers are MP4 and WebM. Missing, unreadable or excluded inputs retain placeholders. A path array with multiple distinct candidates is marked `ambiguous`. The JSON records the status and reason. Out-of-range mapping entries are counted without opening their files.

Linked HTML displays local images and videos inline and links to its own `<stem>.media-<id>.json` attachment manifest. Keep the page, manifest and `<stem>.assets-<id>/` directory together. JSON mode places attachment records in the messages. Each run uses a fresh directory when there are resolved files.

## Local workflow handoff

1. Resolve the requested group and export a separate JSON file for each group and date range. Use explicit `--start` and `--end` and `--no-transcribe` for text and image-metadata collection. Both date arguments are inclusive calendar dates in the exporting machine's local timezone. Use the offsets in `sent_at` when assigning dates in the downstream workflow. If group matching is ambiguous, resolve the group before exporting.
2. Give the downstream Codex or Hermes workflow the local path to the scoped `--format json` export. It provides stable message IDs, a date-bounded conversation, and separate quote and attachment records. Keep raw databases, device keys, caches, and original saved images on the source machine. Pass the selected JSON and any explicitly needed copies of mapped images.
3. Use `conversation.id` and each `messages[].id` for source traceability and repeat detection. Use `sender.id` when distinguishing participants with the same display name. For a reply, `body` is the current message and `quote.body` belongs to the earlier message.
4. An image slot records that the message contains an image. Use the `status` and relative `path` to tell whether the export includes a mapped image. If image content is needed, save the selected image from the WeChat client and map that file to its attachment ID before exporting again. Leave missing or ambiguous images for review. The downstream workflow owns report interpretation, previews, and any separately authorized write.

## Voice model consent

Check both `voice-backend` and `voice-model` in `doctor.py --json` before any export that may include audio.

- Both are `ok`: transcription may run automatically unless the user asks to preserve `[Audio]`; use `--no-transcribe` to disable it.
- `voice-backend` is `warn`: install the optional local stack with the platform setup flag shown by doctor. This installs sizeable libraries but not the model.
- `voice-model` is `warn`: ordinary export leaves `[Audio]` and does not download a model. Ask whether the user wants the approximately 3 GB large-v3 download.
- User approves: rerun with `--transcribe`; the first run downloads the platform model.
- User declines: use `--no-transcribe`.

macOS uses `mlx-whisper`; Windows uses `faster-whisper` CPU int8. Both read `VoiceInfo.voice_data` across the selected account’s numbered media databases. SILK v3 uses `pilk`. The length-framed OPUS_RAW profile uses FFmpeg through a local Ogg Opus stream. Transcripts match messages by `svr_id == server_id`. Conflicting audio for one ID stops transcription to avoid assigning the wrong text.

To transcribe independently or reuse a prior map:

```bash
"$PYTHON" "$SKILL_DIR/scripts/common/transcribe_db.py" CONTACT -o /path/to/voice-map.json
"$PYTHON" "$SKILL_DIR/scripts/common/export_chat.py" CONTACT --voice-map /path/to/voice-map.json -o /path/to/chat.txt
```

The persistent `voice_cache.json` avoids repeat transcription. With `WECHAT_ACCOUNT` set, transcripts and contact overrides use `.private/<account>/voice_cache.json` and `.private/<account>/contacts.json`. Existing files in the installation root stay in place for single-account use without an explicit selection. A selected account starts with its own cache and may need to transcribe existing audio again. Messages without downloaded audio remain `[Audio]`.
