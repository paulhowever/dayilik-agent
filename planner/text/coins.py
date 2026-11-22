"""The coins the bot knows by name: CoinGecko id → the ticker it shows (and Binance trades as <ticker>USDT)."""

CRYPTO_TICKERS = {
    "bitcoin": "BTC", "ethereum": "ETH", "solana": "SOL", "the-open-network": "TON", "binancecoin": "BNB",
    "ripple": "XRP", "dogecoin": "DOGE", "tron": "TRX", "cardano": "ADA",
}
TICKER_TO_COIN = {v.lower(): k for k, v in CRYPTO_TICKERS.items()}
