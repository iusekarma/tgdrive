# TODO

What is left from the performance and reliability audit. Smallest first.

## Setting for the Telegram API address (`TG_API_BASE`)

`TelegramTransport` already takes `api_base`, but `Config.make_transport()`
in `backend/app/config.py` never passes one. Add a `TG_API_BASE` setting,
defaulting to `https://api.telegram.org`, and document it in the README's
settings table and in `backend/.env.example`.

This is a few lines. It lets the server use a Bot API server of your own,
or a proxy.

## Keep the video preview queue across restarts

`ServerSheets` in `backend/app/videosheets.py` keeps its queue in memory.
The videos waiting for previews after an upload are lost when the server
restarts. Those that were only waiting out the 2 minutes left for the
browser that uploaded them are lost too.

Keep the queue in the database, as the `jobs` table does for downloads, or
in a small table of node ids and levels. Load it again when the drive is
opened (`Storage.on_drive_opened`).

Rewriting old chunks and reading music tags are also forgotten on restart.
Starting them again picks up what is still to do, so they matter less.

## Stray copies from the forward that refreshes a file reference

`TelegramTransport._file_id_from_message()` forwards a message to get a
`file_id` this bot can use, then deletes the forwarded copy. It is used
when a stored `file_id` no longer works. If the forward fails after
Telegram posted it (a read timeout or a dropped connection), the retry
forwards again, and the first copy is never deleted.

This is rare and harmless: the copy is a duplicate of an encrypted chunk.
`sendDocument` already handles the same case (`_find_duplicates`).
Forwarded copies keep the original's file name, so they need another way to
be found, for example by the forwarded message's date or `forward_origin`.

## Measure against real Telegram

None of the speed work has been measured against real Telegram:

- parallel chunk sends
- reading from the browser while sending
- several small files at once
- read-ahead on downloads

The 2x download figure came from a simulation (150 ms latency, 8 MB/s per
connection). Run the server with `TGDRIVE_DEBUG=true`, upload and download
a large file, and watch the **Server activity** page:

- speed to and from Telegram
- rate-limited waits
- event-loop lag

Then tune these settings from what you see:

- `TG_PARALLEL_SENDS` (default 3)
- `TGDRIVE_UPLOAD_PARALLEL` (default 2)
- `RANGE_WINDOW_MAX` and `READ_AHEAD_AFTER` in `storage.py`

## Several bots

Telegram's limit of about 20 messages a minute to a channel applies to each
bot. A pool of 2 to 4 bot tokens would raise the upload ceiling that many
times.

- Each chunk row needs to record which bot sent it. A `file_id` only works
  for the bot that received it; any other bot has to fall back to
  `forwardMessage`, which is slower and counts against posting limits.
- Sends go to the bot whose flood wait ends first. Reads go through the bot
  that owns the `file_id`.
- Thumbnails, sheets and snapshots also record their bot, or always use
  the first one.

This is worth doing only if uploads often wait on flood limits. Those show
as rate-limited waits on the Server activity page.

## Run your own Bot API server

A `telegram-bot-api` server in `--local` mode removes the 20 MB download
limit. That allows chunks of up to 2 GB, so far fewer messages, flood waits
and round trips per file.

In local mode, `getFile` returns a path on that server's disk rather than
a download URL. Reading a chunk then means reading that file, which needs a
shared volume or a small file server next to it.

Existing chunks keep working, because the chunk size is stored for each
file. This builds on the `TG_API_BASE` setting.
