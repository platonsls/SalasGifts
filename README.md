# SalasGifts

Telegram bot for group activity lotteries and last-message challenges.

## Features
- Configure events in the bot's private chat.
- One text message during an active lottery adds one ticket, subject to a per-user cap.
- Configure lottery description and winner count.
- Last-message challenge with configurable duration.
- Separate warning at 30 seconds remaining and an edited 10-to-0 countdown.
- Event replies only; ordinary group chat is ignored.

## Run locally
1. Create a bot with @BotFather and copy its token.
2. Disable Group Privacy in BotFather so the bot can read group messages.
3. Install Python 3.10+ and run:
   `pip install -r requirements.txt`
4. Set `BOT_TOKEN` in your environment (or in a local .env file).
5. Run `python bot.py`.
6. Add the bot as group admin and run `/setup` in the group as an administrator.
7. Open the bot in private chat, send `/start`, and configure events.

## Railway
1. Create a Railway project and deploy this GitHub repository.
2. Set the `BOT_TOKEN` variable in the service Variables.
3. Add a persistent volume mounted at `/data`.
4. Set `DB_PATH=/data/salasgifts.db`.
5. Deploy. The start command is `python bot.py`.

## Notes / current scope
This is an initial deployable baseline. Lottery ticket accounting is implemented, but automatic lottery closing and random winner selection are not yet implemented. The configured winner count is currently included in the published event terms only. Tickets currently count text messages (not media-only posts). SQLite requires a persistent Railway volume to retain state across deployments. A single active bump timer per group is held in process memory and will reset on service restart.
