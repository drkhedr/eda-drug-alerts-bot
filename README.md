# EDA drug alerts bot

Telegram bot that watches the Egyptian Drug Authority's page of recall (سحب) and commercial fraud
(غش تجاري) notices and sends each new one, with its details, to subscribers and one channel.

- **Cloudflare Worker** (`worker/`, free plan): answers `/start`, `/stop`, `/latest`, `/help` at once
  and keeps the subscriber list.
- **GitHub Actions** (`bot.py`, `.github/workflows/bot.yml`): checks the EDA page at :07 and :37 every
  hour, reads the PDFs and sends the alerts. GitHub can start a run late or skip one.

## Setup (in a phone browser; the GitHub app cannot add secrets)

1. **Telegram:** in @BotFather send `/newbot` and copy the token. Create a channel, then add the bot
   under Administrators with permission to post.
2. **Cloudflare:** create a free account and open **Compute > Workers & Pages** once, so the account
   gets its workers.dev address. Then create an API token with the **Edit Cloudflare Workers**
   template, limited to your account, and copy it.
3. **GitHub:** in this repository, Settings > Secrets and variables > Actions:
   - Secrets: `TELEGRAM_BOT_TOKEN` and `CLOUDFLARE_API_TOKEN`
   - Variables: `TELEGRAM_CHANNEL` = `@yourchannel`
4. **Start:** Actions > Drug alerts bot > Run workflow > `setup`. This deploys the Worker, connects
   Telegram and records the existing notices without sending them.
5. Run workflow > `test-channel` posts the newest existing notice to the channel.

Private channel: after step 4, send the bot `/start`, then add it to the channel as admin. It replies
with the channel's id (`-100...`), which goes in `TELEGRAM_CHANNEL`.

If setup says the Cloudflare token can see several accounts, add the variable `CLOUDFLARE_ACCOUNT_ID`.

## Behaviour

- Details are copied from the notice's PDF. If they cannot be read reliably, the PDF itself is sent.
- If a PDF will not download, the bot retries on the next two checks, then sends the title and link.
- If the site replaces a notice's file, it is sent again, marked as updated.
- More than 15 new notices at once usually means the site changed, so they are held:
  run `send-held` or `drop-held`.
- GitHub emails you after three failed checks in a row, then about once a day.
- A network failure in the middle of a send can, rarely, repeat one message.

## Security and data

- The Worker accepts Telegram's calls only with a secret header, and the GitHub job only with a key.
  Both are derived from the bot token. If you change the token in BotFather, update the GitHub
  secret and run `setup` again.
- Subscriber chat ids live in the Worker's storage. `state/` here lists handled notices, plus the ids
  still waiting for an alert that failed to send. Keep this repository private.

## Tests

`pip install -r requirements.txt pytest`, `npm install` in `worker/`, then `pytest`. They use local
stand-ins for Telegram and Cloudflare's local runtime. `crawler/` is a copy of the project's crawler.
