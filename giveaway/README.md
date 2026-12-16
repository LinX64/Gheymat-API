# Giveaway bot

A Cloudflare Worker for the Instagram giveaway. Someone comments on the post, ManyChat confirms they follow us and calls `/mint`, and the Worker returns a one-time code and a Telegram link. In Telegram the bot checks the person is a member of our channel and hands out one prize code (a store promo code for the iOS or Android app). Each Instagram user and each Telegram user gets at most one prize.

All state lives in one SQLite-backed Durable Object (`Giveaway`, binding `GIVEAWAY`, one instance named `main`). The Worker only checks the secrets and forwards to it. Prize codes are never stored in this repository; they are loaded through `/pool`.

## Files

`index.js` (Worker and Durable Object), `wrangler.toml`, `package.json` (module type only, no dependencies), `test/giveaway.test.js` (run `node --test giveaway/test/*.test.js` from the repository root).

## Settings

Secrets, set with `npx wrangler secret put <NAME>`:

- `MINT_SECRET`: bearer token ManyChat sends to `/mint`.
- `ADMIN_SECRET`: bearer token for `/pool`.
- `TELEGRAM_TOKEN`: the bot token from BotFather.
- `TELEGRAM_WEBHOOK_SECRET`: the `secret_token` given to `setWebhook`.

Variables in `wrangler.toml`: `BOT_USERNAME` and `APP_STORE_ID` (replace the placeholders), `CHANNEL`, `CHANNEL_URL`.

The bot must be an administrator of the channel, otherwise Telegram will not tell it who is a member.

## Deploy

From `giveaway/`:

1. `npx wrangler deploy`
2. `npx wrangler secret put MINT_SECRET`, then the same for `ADMIN_SECRET`, `TELEGRAM_TOKEN` and `TELEGRAM_WEBHOOK_SECRET`.

## Telegram webhook

```
curl -s "https://api.telegram.org/bot$TELEGRAM_TOKEN/setWebhook" \
  -d "url=https://gheymat-giveaway.<account>.workers.dev/telegram" \
  -d "secret_token=$TELEGRAM_WEBHOOK_SECRET" \
  -d 'allowed_updates=["message","callback_query"]'
```

## Load the prize codes

```
curl -s -X POST https://gheymat-giveaway.<account>.workers.dev/pool \
  -H "Authorization: Bearer $ADMIN_SECRET" \
  -H "Content-Type: application/json" \
  -d '{"ios":["CODE-1","CODE-2"],"android":["CODE-3"]}'
```

Codes already in the pool are skipped. The answer is the remaining count per platform. `GET /pool` with the same header returns the remaining counts and `given`, the number of prizes handed out.

## ManyChat

Add an External Request action:

- Method: POST, URL `https://gheymat-giveaway.<account>.workers.dev/mint`
- Header: `Authorization: Bearer <MINT_SECRET>`, `Content-Type: application/json`
- Body: `{"ig_id":"{{user id}}"}`
- Response mapping: save `link` (JSON path `$.link`) into a custom field, then send that field in the DM.

The same user always gets the same code back.
