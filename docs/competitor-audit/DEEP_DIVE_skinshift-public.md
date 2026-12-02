# Deep dives — CS2-Marketplace-Trading-System

## Skinshift: account and marketplace isolation

Relevant paths in the public source are `src/Connector.*`, `src/Trading.Orleans.Implementations/MarketplaceListings/`, `src/Trading.Orleans.Implementations/SaleAttempts/`, `src/Trading.Orleans.DataAccess/Tables/`, and `accounts-api/src/steam/`. The connector boundary and sale-attempt state machine support a single writer per account and a durable reconciliation path after timeouts. Adopt the pattern as a provider-neutral intent contract.

## CSFloat: read-only market signals

The official API documents `GET https://csfloat.com/api/v1/listings`, cursor pagination, 50-item pages, float/paint/sticker filters, and integer-cent prices. The public float-aware implementation adds `Retry-After`, exponential backoff, a five-comparable minimum, and persisted six-hour dedupe. Use those ideas for discovery and alerts. Keep writes behind existing gates.

## Skinport and rate budgets

The official docs state a global limit of 1,000 requests/hour and a combined 8 requests/5 minutes for `/v1/items` and `/v1/sales/history`. The responses are cached for five minutes. A client should send the API key, wait beyond the fixed window after 429, and avoid retrying during the block.

## Cross-game patterns

Rust, TF2, and Dota require a canonical item schema that retains app id, variant/style, attributes, tradability, and giftability. TF2 price and reputation APIs must follow declared quotas. Dota and Rust expansion should begin with signed-out inventory and price intelligence.

## Unsafe methods observed

Public projects also show proxy rotation, logged-in token scraping, CAPTCHA bypass, multi-account quota splitting, and automated raffle/reward actions. These methods bypass controls or create credential risk. Record them for detection and threat modeling only. Do not add them to this repository.

