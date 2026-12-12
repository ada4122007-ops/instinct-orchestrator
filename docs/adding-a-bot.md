# Adding one more bot to the room

The same steps every time, for Qwen, Muse, or anything after them.

1. **The token goes into the vault, never the chat.** The owner fills it through a vault
   link as a login item ("Telegram bot token - <name>"), with sandbox copy allowed.
   Read it with `tools vault write-file`; the value never appears in a message or a log.
2. **Name it what it is.** `getMe` returns the bot's real username and display name.
   If they differ from what the owner called it, wire the real ones and say so; do not
   rename a bot the owner did not ask to rename.
3. **One command wires it:** `sh scripts/add_worker_bot.sh <handle> <bot-username>
   <token-file> [soul-file]`. It checks the token belongs to that bot, adds the handle
   and the username table, writes the `<HANDLE>_BOT_TOKEN` secret, deploys the Worker,
   and points the bot's webhook at `/tg/<handle>/<secret>`.
4. **The soul is the bot's own.** `agents/souls/<handle>.md` gives it its name, its job,
   and the room's rules. A bot never introduces itself as another bot.
5. **Two things only the owner can do:** add the bot to the group, and make it an admin
   (or BotFather `/setprivacy` -> Disable). A bot with privacy on receives only messages
   that mention it or reply to it, so it cannot take part in the general-message rule.
6. **Prove it, then report.** Dry probe first (`?dry=1`, nothing is sent), then the first
   real reply in the group: report its real round-trip time and the answer itself.
