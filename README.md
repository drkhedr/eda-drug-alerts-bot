# EDA drug alerts bot

Telegram bot that watches the Egyptian Drug Authority's page of recall (سحب) and commercial fraud
(غش تجاري) notices and sends each new one, with its details, to subscribers and one channel.

- **Cloudflare Worker** (`worker/`, free plan): answers `/start`, `/stop`, `/latest`, `/help` at once
  and keeps the subscriber list.
- **Web app** (`worker/public/`): the same Worker serves a page, opened from the bot's menu button,
  where people browse and search the notices, and an admin panel with stats and broadcasts.
- **GitHub Actions** (`bot.py`, `.github/workflows/bot.yml`): checks the EDA page about every 30 minutes,
  reads the PDFs and sends the alerts. The Worker starts these checks, see below.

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

## Starting the checks on time

GitHub's own schedule can be late or skip runs, so the Worker starts the checks. Every
10 minutes it looks at when the last check was, and starts one if that was over 25 minutes ago. GitHub's
schedule stays on as a backup. This needs a GitHub token:

1. Create a fine-grained personal access token limited to **only this repository**, with the repository
   permission **Actions: Read and write** and nothing else.
2. Save it as the secret `CHECK_TRIGGER_TOKEN`, then run the workflow with `setup`.

Without the token, only GitHub's schedule starts checks. If GitHub stops accepting the token, for
example because it expired, the bot messages the admin once a day.

## Admin panel

Send the bot `/admin`. Only the admin gets the button, and the Worker checks Telegram's signature on
every request, so the page's address alone shows nothing. The admin is the owner of the channel in
`TELEGRAM_CHANNEL`. To choose someone else, or several people, set the variable `TELEGRAM_ADMIN_ID`
to their Telegram ids, separated by commas. Changes apply after the next `setup` run.

- Broadcasts go to subscribers, not to the channel, in batches of 40 to fit Cloudflare's free plan:
  very roughly 10 minutes for 5,000 people. People who blocked the bot are removed.
- Stats are daily totals; who opened the web app or used a command is not recorded.

## Web app

- It shows the notices of the two newest years on the EDA page. Older ones it already has are kept.
- Each check adds new notices. The PDFs' details are filled in over several runs: up to 8 minutes in
  a run started by hand, 10 seconds in a scheduled one.
- If updating it fails, the run's log says so, but alerts continue and it is not a failed check.
- An Arabic spelling also finds English names that sound alike, listed separately as a guess.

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
- The admin panel accepts Telegram's proof of identity for 6 hours after it is opened.
- Subscriber chat ids live in the Worker's storage. `state/` here lists handled notices, plus the ids
  still waiting for an alert that failed to send. Keep this repository private.

## Tests

`pip install -r requirements.txt pytest`, `npm install` in `worker/`, then `pytest` and `node --test tests/test_search.mjs`. They use local
stand-ins for Telegram and Cloudflare's local runtime. `crawler/` is a copy of the project's crawler.
