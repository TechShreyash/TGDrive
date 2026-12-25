# Let saved Main Bot settings override the environment

Changing the **Main Bot** token or its **Allowed Users** needed an environment edit and a container restart, while **Storage Bot** credentials were already managed live in Connections. TGDrive now reads `MAIN_BOT_TOKEN` and `TELEGRAM_ADMIN_IDS` only until the owner first saves that setting on the website. From then on the saved value in MongoDB wins, and later edits to that environment variable have no effect.

## Considered Options

- Environment only (the v2.2 behaviour): one obvious source of truth, but every change needs server access and a restart, and a new owner has to find their numeric Telegram user ID before the bot can start.
- Environment always overrides the saved value: keeps deployment files authoritative, but website edits would silently revert on the next restart.
- Merge environment and saved Allowed Users: removing someone on the website would not remove their access while the environment still lists them.

## Consequences

- Existing installations keep their environment values until the owner saves a change. Wherever its token comes from, a Main Bot without the required storage channel permissions stays off until they are fixed.
- The Main Bot follows the same precedence as Storage Bots. An operator who edits `.env` after saving on the website must change the value on the website instead.
- Encrypted backups carry both settings. A restored drive keeps its Main Bot turned off until the owner enables it, so a test restore and the original drive do not both import the same files.
