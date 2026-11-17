# Account needs (what only the account owner can do)

Status 17 Nov 2026. Nothing here blocks the portfolio piece; these are optional upgrades.

1. **Signed webhooks live (optional, costs money):** respond.io's Webhook integration needs the Advanced plan. On the Growth trial, Settings > Integrations > Webhook > Add Webhook shows "Upgrade to unlock Webhook". If the workspace is ever upgraded (or a client on Advanced asks for it), add the webhook pointing at `/webhook/respondio`, store the signing key in the Keychain, and re-run the live test in webhook mode. Not done: no spend without Parish's OK.
2. **WhatsApp / Instagram / Messenger live test (optional):** needs a verified WhatsApp Business number or a Facebook page connected to respond.io. Not done.
3. **Trial end:** the respond.io Growth trial ends 24 Nov 2026. No card was entered. The access token "Access Token 1" (Keychain item `respond-io-api-token`) stops working then; delete it in Settings > Integrations > Developer API if the workspace is kept.
