# Skinshift connector state-machine review

Date: 2026-12-02
Status: documentation-only competitor audit. This file proposes no runtime, workflow, encrypted-configuration, price, cap, account, marketplace, or deployment change.

## Evidence boundary

This review uses only public plaintext evidence:

- this repository's plaintext `README.md` and `.gitattributes` at base commit `175e93eaaddbb9d3ee95f842a19a5f46d5c9864f`;
- the plaintext merged audit document [`IMPLICIT-STATE-MACHINES.md`](https://github.com/ChardXBT/CS2-Marketplace-Trading-System/blob/fe21a4a6805e3014f74bd81e78b328a8dc11058a/IMPLICIT-STATE-MACHINES.md) and public merged PR [#3](https://github.com/ChardXBT/CS2-Marketplace-Trading-System/pull/3);
- public repository [`marcusmalloc/skinshift-public`](https://github.com/marcusmalloc/skinshift-public) at commit `8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0`, especially [`docs/architecture.md`](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/docs/architecture.md);
- public issue and pull-request metadata in this repository.

`AGENTS.md`, most Python source, most tests, runtime state, and most docs in this checkout are git-crypt ciphertext. They were not decrypted or read. No git-crypt key, credential, cookie, environment secret, browser profile, live marketplace, Steam session, trade, purchase, sale, listing, bid, or CAPTCHA/anti-bot bypass was used. Skinshift source text is untrusted public evidence, not proof of production behavior.

This is not a second ledger audit. Draft PR [#79](https://github.com/ChardXBT/CS2-Marketplace-Trading-System/pull/79) covers append-only ledger/idempotency design. Draft PR [#64](https://github.com/ChardXBT/CS2-Marketplace-Trading-System/pull/64) is the blocked broad state-machine audit for issue [#51](https://github.com/ChardXBT/CS2-Marketplace-Trading-System/issues/51); it does not compare Skinshift and stops at the encryption boundary. This review is scoped to connector ownership, sale-attempt lifecycle, write ambiguity, and reconciliation. The existing unmerged branch `research/competitor-audit-2026-12` contains a broad competitor survey but no connector state-machine review at this path.

## Executive comparison

Skinshift has an explicit, database-backed sale-attempt lifecycle. It separates thin marketplace connectors from planners, sync executors, Steam account operations, durable rows, and reconciliation. Its best property is not any single status enum; it is the combination of forward-only transitions, marketplace-scoped identity constraints, a planner that refuses to relist in-flight or attention-required items, and recovery observations that can create rows for sales the bot missed.

This repository's public evidence describes a CSFloat buy-order monitor, not a multi-marketplace sale-listing system. There is no public evidence of a like-for-like `sale_attempt` machine here. The closest implicit machines are missing-buy-order disposition, one-time bid lifecycle, temporary rotations, managed overlays, mutation dispatch, scheduler deferral, and write-outcome strings. The merged implicit-state audit found that many of those machines encode state through boolean combinations, string sentinels, file membership, and field presence rather than a closed transition contract.

The key migration-neutral lesson is: **do not copy Skinshift's marketplace behavior; copy its explicit boundary discipline**. Before any future sale/listing connector exists here, every externally visible mutation should have one accountable writer, a durable intent or an explicit reason no pre-write intent is possible, a closed outcome vocabulary, a reconciliation owner, and offline crash/ambiguity tests.

## Skinshift connector boundary

### Layers

Skinshift's public architecture separates five layers:

1. **Connector clients.** `Connector.MarketCsgo`, `Connector.Csgoempire`, `Connector.Skindeck`, and other `Connector.*` projects are thin API clients. For example, `MarketCsgoClient` receives an `HttpClient` and API key, serializes endpoint calls, enforces timeouts, parses responses, redacts telemetry URIs, and throws typed exceptions for malformed or marketplace-specific failures. It exposes endpoint-shaped operations such as `AddToSaleAsync`, `SetPriceAsync`, `RemoveFromSaleAsync`, `TradeRequestGiveP2PAllAsync`, and `TradeReadyAsync` ([client lines 7-48, 175-236, 262-275](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/src/Connector.MarketCsgo/Client/MarketCsgoClient.cs#L7-L48)). It does not own Postgres rows, grain state, pricing policy, or Steam actions.
2. **Planner.** `MarketplaceListingPlannerBase` reads inventory, active listings, prices, and sale-attempt rows, then emits planner actions. The architecture explicitly says the planner never calls the marketplace ([architecture lines 46-57](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/docs/architecture.md#L46-L57)). It also blocks relisting when a sale attempt is in flight or needs attention ([planner lines 249-276](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/src/Trading.Orleans.Implementations/MarketplaceListings/MarketplaceListingPlannerBase.cs#L249-L276), [SaleAttemptListingPlanner lines 8-25](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/src/Trading.Orleans.Implementations/SaleAttempts/SaleAttemptListingPlanner.cs#L8-L25)).
3. **Sync executor.** `MarketCsgoTradeStateSync` and `EmpireTradeStateSync` translate planner actions into connector writes, then convert outcomes into state-machine candidates and persist them. These classes sit at the write boundary and are also the reconciliation readers.
4. **Account service.** The silo never talks directly to Steam. `accounts-api` owns Steam sessions, inventory sync, sending offers, and confirming offers ([architecture lines 117-132](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/docs/architecture.md#L117-L132)).
5. **Durable records.** Postgres holds accounts, items, trade offers, sale attempts, operation events, ledger entries, purchases, and buy orders; Orleans/Redis holds operational grain state such as run flags, schedules, balances, rate limits, and tokens ([architecture lines 134-154](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/docs/architecture.md#L134-L154)).

This is a useful boundary because a connector can be replaced or replayed without changing the lifecycle contract. It is also limited: connector errors and sync persistence are separate steps, so the sync executor—not the connector—must resolve ambiguity.

### Account ownership and single writers

Skinshift's architecture says every marketplace grain for a Steam account uses the `steam_account.id` as its key. `MarketCsgoGrain` and `CsgoempireGrain` are therefore account-scoped writers for their marketplace. `SkindeckGrain` is a singleton key `0` managing every Skindeck bot ([architecture lines 5-24](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/docs/architecture.md#L5-L24)).

The important boundary is not merely Orleans. It is the pairing of:

- one logical writer identity (`marketplace_account_id`, `steam_account_id`, marketplace);
- database partial unique indexes for external listing IDs, external trade IDs, and one open sale attempt per marketplace account/item ([schema lines 396-418](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/src/Trading.Orleans.DataAccess/Database/Migrations/1778699647_initial_schema.sql#L396-L418));
- feature flags `is_active` and `is_selling` checked before write work, with selling required for new listings, updates, and trade offers ([architecture lines 27-33](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/docs/architecture.md#L27-L33)).

`SkindeckGrain` is a deliberate exception to per-account grain shape: one singleton serializes all Skindeck accounts. That is still a single-writer boundary, but it couples unrelated accounts' scheduling and failure isolation. The pattern to transfer is **one explicitly named writer per external account surface**, not necessarily one process per account.

## Skinshift sale-attempt machine

### Closed states and transition direction

Skinshift defines `PENDING`, `LISTED`, `ITEM_SENT`, `ESCROW`, `SOLD`, `FAILED`, `CANCELLED`, and `DISPUTED` ([DatabaseEnums lines 41-51](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/src/Trading.Orleans.DataAccess/Enums/DatabaseEnums.cs#L41-L51)). `sale_attempt` stores marketplace/account/item identity, external listing/trade IDs, optional Steam trade-offer ID, price/fee fields, attention fields, lifecycle timestamps, raw evidence, and creation/update timestamps ([schema lines 244-277](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/src/Trading.Orleans.DataAccess/Database/Migrations/1778699647_initial_schema.sql#L244-L277)).

The public transition table is:

| Current | Accepted forward movement |
| --- | --- |
| `PENDING` | `LISTED`, `ITEM_SENT`, or later recovery states |
| `LISTED` | `ITEM_SENT`, `ESCROW`, `SOLD`, `FAILED`, `CANCELLED`, `DISPUTED` |
| `ITEM_SENT` | `ESCROW`, `SOLD`, `FAILED`, `CANCELLED`, `DISPUTED` |
| `ESCROW` | `SOLD`, `FAILED`, `CANCELLED`, `DISPUTED` |
| `DISPUTED` | `SOLD`, `FAILED`, `CANCELLED` |
| `SOLD`, `FAILED`, `CANCELLED` | terminal; a move is conflict |

Source matters. `AccountAction` means this system performed an action; `MarketplaceObservation` means the marketplace reported it; `Reconciliation` means absence/presence evidence inferred it; `Manual` is operator input. Only `AccountAction` can introduce `ITEM_SENT`, because the marketplace cannot know that the local system caused Steam delivery ([architecture lines 69-90](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/docs/architecture.md#L69-L90), [state machine lines 252-301](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/src/Trading.Orleans.Implementations/SaleAttempts/SaleAttemptStateMachine.cs#L252-L301)).

Important properties:

- backward movement is ignored rather than silently rewritten;
- direct movement from `PENDING`/`LISTED` to later states is classified as `Recovered`, acknowledging missed intermediate evidence;
- a marketplace observation can create a row for a sale the system never saw;
- terminal states do not move;
- `DISPUTED` and terminal-conflict handling set attention;
- correlation IDs are fill-once: conflicting Steam item/account/marketplace/trade-offer identities keep the old values and set attention; a conflicting external listing ID causes the update to be dropped without attention, a documented but questionable asymmetry ([state machine lines 174-250](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/src/Trading.Orleans.Implementations/SaleAttempts/SaleAttemptStateMachine.cs#L174-L250));
- mutable facts such as list price, expected/net proceeds, fees, raw JSON, and lifecycle timestamps can change even when status does not;
- `SaleAttemptListingPlanner` blocks relisting if any attempt needs attention or is `DISPUTED`, `ESCROW`, or `ITEM_SENT`.

The direct unit tests in `tests/Implementations.Tests/SaleAttempts/SaleAttemptStateMachineTests.cs` cover new recovered observations, ignored marketplace-only `ITEM_SENT`, forward moves, recovery to terminal states, ignored downgrades, external-ID conflicts, fill-once trade-offer IDs, same-status metadata updates, and no-op persistence suppression.

### Reconciliation paths

Market CSGO reconciliation reads active marketplace listings, maps them to Steam items and existing rows, creates or updates candidates as `LISTED` or `ESCROW`, and then marks open rows `CANCELLED` when their external listing is absent and the item is no longer in the active marketplace inventory. It deliberately exempts `ITEM_SENT`, `ESCROW`, and `DISPUTED` from absence-based cancellation ([MarketCsgoTradeStateSync lines 144-283](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/src/Trading.Orleans.Implementations/MarketCsgo/MarketCsgoTradeStateSync.cs#L144-L283)).

CSGOEmpire does the same shape with a marketplace-specific status mapping. `Pending`/`Received` map to `PENDING`, `Processing` to `LISTED`, reversible completed/timed-out states to `ESCROW`, completed/credited to `SOLD`, canceled to `CANCELLED`, disputed to `DISPUTED`, and error/declined/timed-out/reversed to `FAILED` ([CsgoempireUtils lines 8-27](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/src/Trading.Orleans.Implementations/Csgoempire/CsgoempireUtils.cs#L8-L27)). Open sales missing from active listings are cancelled unless they are in escrow ([EmpireTradeStateSync lines 185-313](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/src/Trading.Orleans.Implementations/Csgoempire/Services/EmpireTradeStateSync.cs#L185-L313)).

Completed-sale ingestion is independent of active-listing reconciliation. Both Market CSGO and CSGOEmpire read trade history, find or create the sale attempt, move it to `SOLD`, insert sale proceeds, and insert a completed-sale operation event. The ledger/event writers use deterministic external IDs, but the visible code uses check-then-insert rather than a single conflict-classifying upsert. That limitation is already covered in the separate ledger review.

### Durable intents and ambiguous writes

Skinshift is stronger than this repository's implicit machines, but not uniformly write-ahead:

- **Good: Skindeck creates durable pending intent before the risky action.** On a withdraw webhook it validates prices, creates or resolves `PENDING` sale attempts, and only then confirms the Steam offer. If confirmation fails, rows exist with item, marketplace, price, raw webhook evidence, and correlation IDs. Retry can detect prior work instead of starting from nothing ([SkindeckGrain lines 573-755](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/src/Trading.Orleans.Implementations/SkindeckGrain.cs#L573-L755)).
- **Weak: new listings are normally persisted only after marketplace success.** Market CSGO calls `AddToSaleAsync` and only then writes `LISTED`; CSGOEmpire calls `ListItemsAsync` and writes `PENDING` only for returned items. A timeout after the marketplace accepts the write leaves no local intent. Recovery depends on the next marketplace observation creating a row. That is reconciliation, not true write-ahead intent ([MarketCsgoTradeStateSync lines 440-540](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/src/Trading.Orleans.Implementations/MarketCsgo/MarketCsgoTradeStateSync.cs#L440-L540), [EmpireTradeStateSync lines 504-628](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/src/Trading.Orleans.Implementations/Csgoempire/Services/EmpireTradeStateSync.cs#L504-L628)).
- **Weak: Steam-offer mutation precedes outcome persistence.** Market CSGO and CSGOEmpire call `accounts-api` to send/confirm an offer, then persist `ITEM_SENT`. If the process crashes or persistence fails after Steam accepts but before the row update, the only durable evidence may be in `accounts-api` trade-offer tables. CSGOEmpire computes a transition before sending as a validation gate but does not persist it before dispatch, so it is not a write-ahead intent ([MarketCsgoTradeStateSync lines 542-677](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/src/Trading.Orleans.Implementations/MarketCsgo/MarketCsgoTradeStateSync.cs#L542-L677), [EmpireTradeStateSync lines 629-779](https://github.com/marcusmalloc/skinshift-public/blob/8aacc8e5d6f74a55d6ed6103b0e667f12ac4fbf0/src/Trading.Orleans.Implementations/Csgoempire/Services/EmpireTradeStateSync.cs#L629-L779)).
- **Weak: exception classification is partly string-based.** Market CSGO marks `FAILED` only when an exception message contains a specific missing-item string. Other post-send exceptions are logged as errors but do not necessarily produce a terminal or attention state.
- **Weak: batch operations can be partial.** CSGOEmpire lists items in batches of up to 20. A transport failure after a partial remote batch is indistinguishable from no batch until reconciliation. Local rows are created only for response items.
- **Good: ambiguous terminal states fail closed for relisting.** Even if the exact outcome is uncertain, `ITEM_SENT`, `ESCROW`, `DISPUTED`, or `needs_attention` blocks relisting.

The design lesson is not that Skinshift solves durable intent everywhere. It demonstrates two valid complementary controls: write-ahead where possible (Skindeck) and observation-based recovery where the marketplace cannot participate in local transactions (Market CSGO/CSGOEmpire). It also demonstrates why observation recovery is not a substitute for pre-write intent when a duplicate write is dangerous.

## This repository's implicit state machines

The plaintext merged audit documents 14 implicit machines. The most relevant ones are:

| Machine | Public audit finding | Relevance to connector design |
| --- | --- | --- |
| Missing buy-order disposition | A nullable bid result conflated absent, filled, never-created, mismatched, unreadable, and finalize-failure conditions; a roughly ten-condition flag matrix chose recreate, terminal, SOS park, or temp-dead handling. | This is the closest analogue to sale-attempt state. It shows why `None` or transport absence must never directly authorize a money-moving retry. PR #3 says a closed `BuyOrderDisposition` vocabulary and transition function were later added, but the encrypted current implementation could not be reverified here. |
| One-time bid lifecycle | Lifecycle state is spread across config booleans, runtime-only synthesized flags, and `state["one_time_bid_creations"]`; crash or partial rewrite can resurrect or kill a one-shot intent. | This is a durable-intent warning: one logical intent is split across three stores with different durability and ownership. |
| Temporary-bid rotations | Six lifecycle states are string constants in one module but raw literals in another; remote order IDs and timestamps are companion field-presence state. | A connector boundary needs one closed vocabulary and one owner; otherwise a typo or partial migration freezes real-money recovery. |
| Managed-overlay slots | Eleven string states pair overlay and donor orders through config flags and alias matching. | This is a multi-object write lifecycle. It shows the cost of implicit pairing, retargetable aliases, and pending/blocked states without a single reconciliation contract. |
| Mutation action/category dispatch | Free-form action strings are dispatched by prefix, with unknown strings falling through to the temporary-bid executor. | Connector writes need exhaustive outcome/action decoding. Unknown actions must fail closed, never route to a default mutator. |
| Scheduler pending queue | Deferred writes persist hints whose category/target can go stale after config edits; queue membership itself is state. | A durable intent must carry a canonical payload hash/freshness contract, not just a hint. |
| Write outcome strings | `PATCH`, `BID`, rate-limited, soft-rate-limited, ambiguous, and cap outcomes mix mechanism with failure class across parallel vocabularies. | Ambiguous write handling needs a closed outcome taxonomy shared by producer, scheduler, alerting, and reconciliation. |
| Tier-by-file membership | Lifecycle phase is which config file contains the item, rewritten through AST surgery. | File membership is not a safe connector state boundary; remote write lifecycle should not be inferred from mutable configuration location. |

The public README independently states the monitor's intended runtime controls: authoritative live-order reads before reconciliation, observation before writes, preserving ambiguous/in-flight state, bounded writes, atomic snapshots, circuit-breaking on rate limits, and a 24-hour suspension cooldown. Those are strong design claims, but the current encrypted implementation could not be inspected in this checkout. This review therefore treats them as public architecture evidence, not independently verified behavior.

## Side-by-side assessment

| Dimension | Skinshift public pattern | This repository's public evidence | Audit judgment |
| --- | --- | --- | --- |
| Durable intent | Sale-attempt rows in Postgres; strongest pre-write example is Skindeck `PENDING`; listing/send paths often write only after external success. | One-time bid intent is split across config, runtime flags, and state records. Scheduler pending entries are hints. | Skinshift has the clearer durable record shape, but its post-success write paths should not be copied as proof of write-ahead safety. |
| Ambiguous writes | Forward-only state machine; backward observations ignored; terminal transitions conflict; attention blocks relisting. Still has crash windows after external mutation before persistence. | README says ambiguous state is preserved and deferred. Write outcomes include explicit ambiguous labels, but vocabularies are stringly and split. | Both point in the same direction. Skinshift is more explicit; this repo's public audit shows more representable invalid combinations. |
| Single-writer account boundary | Grain key or singleton plus marketplace account ID; database uniqueness reinforces boundary. Skindeck singleton couples accounts. | Public evidence centers one CSFloat monitor process plus supervisor. No public multi-account sale-writer model. Rotations/overlays can span multiple order identities. | Skinshift provides a better account-boundary vocabulary. Any future connector here needs an explicit owner key before writes. |
| Reconciliation | Active-listing sync plus completed-trade history; can recover missed rows; cancellation from absence excludes in-flight states. | README describes live-order reconciliation and preserving ambiguous/in-flight state. Implicit audit shows absence/`None` historically conflated several meanings. | Skinshift's recovery classification is more explicit, but absence-based cancellation still depends on complete authoritative snapshots. |
| Failure isolation | Per-account grains for Market CSGO/CSGOEmpire; singleton for Skindeck; feature flags gate writes. | Process isolation and supervisor evidence are emphasized publicly. | Different architectures; transfer the ownership invariant, not Orleans itself. |
| Evidence model | Postgres rows, raw JSON, operation events, append-only ledger, OpenTelemetry. | Durable JSON state, structured run artifacts, logs, Git checkpoints/receipts. | Both can work. The storage technology is less important than atomicity, conflict classification, retention, and ownership. |

## Migration-neutral checklist

This checklist does not prescribe a database migration, a new connector, or any runtime change. Use it to evaluate any future design on its own terms.

### Boundary and ownership

- [ ] Name exactly one writer for each `(marketplace, account, object type)` mutation family.
- [ ] State whether the writer boundary is process, grain, queue consumer, database lock, or file lock. Prove how duplicate writers are prevented.
- [ ] Keep read-only market data writes separate from money-moving writes, or prove their locks and failure domains cannot interfere.
- [ ] Do not let a singleton coordinator hide cross-account coupling; if one writer owns many accounts, show per-account isolation and blast-radius limits.
- [ ] Keep marketplace connectors thin: endpoint serialization, response parsing, typed transport errors, no lifecycle policy, no durable-state ownership.
- [ ] Keep Steam/session operations behind a separate account boundary; marketplace connectors must not silently become Steam writers.

### Durable intent

- [ ] For each mutation, classify whether pre-write intent is possible. If yes, persist it before the first mutating request. If no, write down the technical reason and the compensating reconciliation control.
- [ ] Include schema version, operation type, marketplace, account scope, subject identity, canonical payload hash, creation time, and writer identity in the intent.
- [ ] Define every crash point: before intent, after intent before dispatch, after dispatch before response, after response before local commit, after local commit before projection update.
- [ ] Never treat a scheduler hint, log line, config flag, tier file, or presence/absence of one field as a complete intent.
- [ ] Make retry payload comparison exact. Same key plus changed subject, price, account, marketplace, or operation type is a conflict, not a retry.

### State transitions and ambiguous outcomes

- [ ] Use a closed state enum or equivalent exhaustive sum type; avoid free-form strings in persisted state.
- [ ] Encode update source separately from state. Do not let marketplace observations claim local causal actions such as `ITEM_SENT`.
- [ ] Make terminal states terminal. Any attempted move is a classified conflict.
- [ ] Classify backward observations as stale/ignored, direct skipped-step movement as recovered, and contradictory identity as attention-required.
- [ ] Do not encode mechanism, transport failure, market data, and retry policy in one string value.
- [ ] Define behavior for timeout, malformed response, 5xx, 429, partial batch, missing object after success, object present after failure, and contradictory external IDs.
- [ ] Keep ambiguous operations blocked from duplicate writes until positively resolved or manually cleared.
- [ ] Validate persisted state at load; unknown values fail closed rather than matching no branch.

### Reconciliation

- [ ] Reconcile only from authoritative snapshots or clearly bounded partial observations. Record completeness, pagination coverage, and observation time.
- [ ] Treat absence as meaningful only when the snapshot is complete for that object family; otherwise preserve prior state.
- [ ] Exempt in-flight, disputed, attention-required, and ambiguous objects from automatic absence-based cancellation.
- [ ] Reconcile external IDs fill-once. Conflicting IDs must not overwrite identity silently.
- [ ] Keep raw evidence private/redacted while storing enough digest/correlation data to replay decisions offline.
- [ ] Make repeat reconciliation idempotent: same inputs produce the same rows and counts; conflicting inputs quarantine.
- [ ] Independent completed-trade/history ingestion must not double-count active-listing observations.

### Safety gates

- [ ] A needs-attention, disputed, in-flight, or ambiguous object cannot be relisted, recreated, repriced, cancelled, or delivered by an automatic path unless that exact transition is the designed recovery action.
- [ ] Feature flags must distinguish active/read permission from selling/mutation permission.
- [ ] Rate limiting, CAPTCHA/session failure, account suspension, and provider terms blocks stop the write family; they are not retried through another identity.
- [ ] No test or fixture should require real credentials, live marketplace reads, or value-moving operations.

## Offline test matrix for any future implementation

These tests are migration-neutral and synthetic. They can be implemented against a state-machine module, a file-backed prototype, a relational prototype, or a mocked connector without changing production behavior.

| Offline test | Setup | Required result |
| --- | --- | --- |
| Closed vocabulary load | Persist each valid state plus one unknown string | Valid states load; unknown state fails closed |
| Exhaustive transition table | Generate every `(current, candidate, source)` triple | Every result is explicitly advanced, recovered, ignored, or conflict; no fallthrough mutation |
| Marketplace cannot claim local send | Current `LISTED`, candidate `ITEM_SENT`, source `MarketplaceObservation` | Ignored or attention; never becomes `ITEM_SENT` |
| Own send can mark sent | Current `LISTED`, candidate `ITEM_SENT`, source `AccountAction` | Advances once and records causal timestamp |
| Backward observation | Current `ESCROW`, candidate `LISTED` | Ignored; current state unchanged |
| Missed-step recovery | Current `LISTED`, candidate `SOLD` | Classified `Recovered`, terminal timestamps filled |
| Terminal immutability | Current each terminal state, candidate every other state | Classified conflict/attention; no overwrite |
| Identity conflict | Same row key but changed item/account/marketplace/trade ID | Original identity retained; attention blocks automation |
| External ID reuse | Same external listing ID under wrong account or payload | Conflict/quarantine, no silent relink |
| Fill-once correlation | Existing trade-offer ID then different candidate ID | First ID retained; attention set |
| Pre-write intent persistence failure | Intent store unavailable | Connector mock receives zero mutating calls |
| Crash before dispatch | Persist intent then kill before connector call | Restart classifies as not dispatched or requires proof before retry |
| Crash after dispatch before response | Fake connector accepts then drops response | Operation remains in-flight/ambiguous; no duplicate automatic retry |
| Crash after response before state commit | Connector returns success then state write fails | Reconciliation finds exactly one external operation and resolves once |
| Post-success persistence failure | First persistence throws, retry uses same fixture | No duplicate external write; recovered row is idempotent |
| Timeout then object appears | First call times out, later observation shows object | Reconciled success without second mutation |
| Timeout then object absent | Complete authoritative snapshot lacks object | Ambiguous/not-confirmed according to contract; absence alone does not prove non-delivery |
| Partial batch | Three-item batch returns one item then transport error | One item reconciled, two remain unresolved; no blind batch retry |
| Duplicate retry same payload | Same idempotency key and hash twice | One external write and one durable result |
| Same key changed price | Same key with different cents | Conflict; automation blocked |
| Complete absence cancellation | Complete snapshot omits a passive `LISTED` row | Reconciliation may cancel with evidence metadata |
| Incomplete absence preservation | Partial/paginated snapshot omits same row | State preserved as uncertain |
| In-flight absence protection | Snapshot omits `ITEM_SENT`, `ESCROW`, `DISPUTED`, or attention row | Not cancelled automatically |
| Manual/out-of-band sale | History shows sale with no prior row | Recovery creates closed row with source/evidence, without inventing send causality |
| Duplicate history replay | Same completed-sale fixture ingested twice | Same state, one event/money fact, stable counts |
| Conflicting history replay | Same external ID but different item/amount | Conflict/quarantine; no overwrite |
| Rate-limit outcome | Connector fixture returns 429/quota exhaustion | No mutation retry inside blocked window; state uses explicit rate-limit class |
| Malformed response | Connector returns non-JSON or missing ID after write shape | Classified ambiguous; no success write |
| Snapshot clock skew | History timestamps before/after local boundary | Coverage metadata prevents false absence inference |
| Redaction fixture | Raw evidence contains synthetic secret-like strings | Public artifact contains no credentials, cookies, item/account identifiers, or strategy values |

The existing plaintext receipt tests in this repository do not execute this matrix. They validate a different public receipt contract. Implementing this matrix would be a separate owner-approved offline prototype, not part of this documentation-only change.

## Recommended design constraints, not a migration plan

1. Treat Skinshift's connector layering as a reference boundary: connector client, planner, sync executor, account service, durable state, reconciliation.
2. Treat its sale-attempt machine as evidence that explicit source-aware transitions are practical across multiple marketplaces.
3. Do not copy its post-success-only listing persistence as a durable-intent model. Tighten it before applying the pattern here.
4. Do not copy Orleans, Postgres, or Redis wholesale. The transferable invariants are ownership, closed transitions, conflict classification, and replayable reconciliation.
5. Do not infer current runtime compliance in this repository from either README claims or the older audit. Owner-side decrypted review is required before implementation work.
6. Preserve this repository's existing fail-closed posture: absence of evidence, ambiguous writes, incomplete scans, and unknown state must not authorize money-moving retries.

## Owner questions

1. Is a future sale/listing connector even in scope for this repository, or should this audit apply only to buy-order and recovery state machines?
2. Should the writer boundary remain a single supervised Python process, or is multi-account/multi-marketplace concurrency an explicit future requirement?
3. Which current store is intended to be authoritative for durable intents: Git-checkpointed JSON state, local atomic files, receipts, a relational database, or another owner-approved store?
4. Should pre-write intents be required for every marketplace mutation, including cancellations and price decreases, or only for spend/inventory-moving operations?
5. Are external marketplace observation snapshots sufficiently complete and authoritative to justify absence-based cancellation in any current connector?
6. Should ambiguous operations ever resolve automatically from positive external evidence, or always require owner review?
7. Should raw evidence remain encrypted/private with only redacted digests in public documentation and tests?
8. Should the owner permit an offline synthetic prototype of the test matrix, using fake connectors and no real state, as a follow-up `devin-free` issue?
