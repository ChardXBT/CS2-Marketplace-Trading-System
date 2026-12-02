# Competitor audit — CS2-Marketplace-Trading-System

Research date: 2026-12-02. Branch: `research/competitor-audit-2026-12`.

This directory records public-source findings. It does not contain credentials, cookies, API keys, private responses, or authenticated probe output. Unsafe or prohibited techniques are described as risk intelligence only.

## Sources analysed

| Source | Evidence | Quality | Transferable lesson |
|---|---|---:|---|
| [skinshift-public](https://github.com/marcusmalloc/skinshift-public) | Orleans grains, connector projects, sale state machine, encrypted credentials | A | durable intents and reconciliation |
| [CounterSnipe](https://github.com/srtt16/countersnipe) | multi-source valuation, circuit breaker, 7-day hold tracking | B | confidence scoring and visible crash recovery |
| [float-aware arb](https://github.com/FluffyProgramming/cs2-arb) | cursor client, Retry-After/backoff, float-band comps, persisted dedupe | B | alert-only signals with bounded budgets |
| [cs2-arb-bot](https://github.com/Quido0/cs2-arb-bot) | fee math, liquidity floor, price caps | C | reject thin or fee-negative spreads |
| [Riftwalk](https://github.com/rftwlkdev/riftwalk) | browser extension caches, phase pricing, trade-offer reads | B | TTLs and bounded caches; token paths are sensitive |
| [ArchiSteamFarm](https://github.com/JustArchiNET/ArchiSteamFarm) | mature Steam session, IPC, plugins and background work | A | isolate session control from business logic |
| [backpack.tf API terms](https://next.backpack.tf/developer/terms) | public limits and anti-scraping rules | A | use declared quotas and one account per budget |

## Side-by-side matrix

| Capability | This repo today | Best public pattern | Gap |
|---|---|---|---|
| discovery | existing provider flow | cursor/frontier plus cache TTL | add source freshness and frontier receipts |
| pricing | repo-specific policy | float/sticker/liquidity confidence | share a canonical item and fee model |
| rate limits | local policies | typed budget, Retry-After, circuit breaker | provider budget service |
| reliability | supervisor and state docs | intent ledger plus reconciliation | unify ambiguous-write handling |
| authentication | dedicated profiles or API keys | isolated session service | never copy token-scraping shortcuts |
| safety | dry-run and holds | human gates on protected actions | contract tests and no unsafe fallback |

## Seed comparison

Skinshift is strongest on account and marketplace isolation, durable ledger state, and explicit sale attempts. This repository is stronger where its fail-closed gates, provider-specific evidence, and operational receipts are already enforced. The upgrade target is to combine those strengths without widening the live write surface.

## Evidence limits

The seed X URL was absent. Public HEAD commits do not prove production correctness. No authenticated calls, purchases, trades, redemptions, CAPTCHA solving, proxy rotation, or live-process changes were performed.

