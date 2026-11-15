"""The Mini App: an aiohttp server in the bot's own process and loop,
off by default (WEBAPP_PORT=0). Core: it never imports a feature. Who is asking comes only from Telegram's signed
initData (auth.py), his context only from tenants.person(uid) (server.py)."""
