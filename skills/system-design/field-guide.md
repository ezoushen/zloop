# System design field guide

Contents:
- [Application capacity and failure domains](#application-capacity-and-failure-domains)
- [Caches and edge delivery](#caches-and-edge-delivery)
- [Storage and concurrent writes](#storage-and-concurrent-writes)
- [Replication, partitioning and consistency](#replication-partitioning-and-consistency)
- [Traffic spikes, queues and retries](#traffic-spikes-queues-and-retries)

The five topics come from Vineer Pasam's illustrated guide. The probes here translate
them into decisions. Use the deployed engine's guarantees and measurements from the
affected operation. Numerical examples are illustrative. [Original five pages](https://x.com/vineerpasam/status/2126650898353197156)

## Application capacity and failure domains

Separate “can one instance serve the peak?” from “can the operation survive its loss?”
Measure offered requests per second, successful throughput and tail latency together.
Track the saturated resource. Extra app instances may only increase contention on a
shared database. A larger instance is a candidate for a resource ceiling. Independent
instances become relevant when continued service during a failure is required. Size
the survivors for the displaced traffic. [Google SRE on service objectives](https://sre.google/sre-book/service-level-objectives/) · [AWS on failover capacity](https://docs.aws.amazon.com/wellarchitected/latest/framework/rel11-bp02.html)

Trace a second request arriving on another instance. Identify which session, upload
or in-progress operation must survive replacement and where that state lives.
Use transport-layer balancing to distribute connections, or HTTP routing when the
URL determines the backend. Test the traffic mix if long-lived requests skew the load.
Exercise a drained instance or lost zone at representative peak in a test environment.
Observe the client, including time to recovery and the shared dependencies on its path.
[AWS on stateless compute](https://docs.aws.amazon.com/wellarchitected/latest/framework/rel05-bp06.html) · [HAProxy on TCP routing](https://www.haproxy.com/documentation/haproxy-configuration-tutorials/protocol-support/tcp/)

## Caches and edge delivery

Identify the authoritative value, who may see it, how often reads repeat, and how old
the result may be. In cache-aside, a miss reads the origin and fills the cache.
Deleting a key after a write still allows an older concurrent fill to arrive late.
Trace that interleaving. For write-through, specify what happens when only one write
succeeds. For write-back, identify which acknowledged updates survive a crash.
Set expiry from the permitted reuse window. Under memory pressure, test whether
evicting the least recently or least frequently used entries better preserves the
working set. [AWS on caching tradeoffs](https://aws.amazon.com/builders-library/caching-challenges-and-strategies/) · [Redis eviction policies](https://redis.io/docs/latest/develop/reference/eviction/)

For shared HTTP caches, verify cache keys, authorization and reuse directives. Give
immutable assets versioned URLs. Test two users and two content variants where relevant.
At peak, estimate origin reads/s as cacheable reads/s × miss fraction plus bypass
reads/s. Compare warm, cold and hot-key expiry cases. Coalesce concurrent fills for
one key and stagger expiries across keys if the origin needs protection. Measure client
latency, freshness and origin load together. [HTTP caching, RFC 9111](https://www.rfc-editor.org/rfc/rfc9111.html) · [AWS on cold caches](https://aws.amazon.com/builders-library/caching-challenges-and-strategies/)

## Storage and concurrent writes

List the reads, writes, joins and invariants on the critical path. Check the existing
store first. A relational design is a natural baseline when joins and transactions
matter. Key-value lookup, document retrieval,
partition-local scans and graph traversal justify different layouts. Choose one by the
access pattern and transaction boundary it must support. Inspect the plan with
representative cardinality and skew. Compare read time, index size and write cost.
An optimizer may prefer a scan or use some columns of a composite index. [PostgreSQL query plans](https://www.postgresql.org/docs/current/using-explain.html) · [Multicolumn indexes](https://www.postgresql.org/docs/current/indexes-multicolumn.html)

State the invariant as an observable outcome. For one remaining seat, start two
reservations together. Exactly one may commit and stock must stay nonnegative.
Check what the deployed isolation level guarantees. Possible mechanisms include
a conditional update, uniqueness constraint or serializable transaction with
whole-transaction retry. Verify both caller results and final durable state.
[PostgreSQL transaction isolation](https://www.postgresql.org/docs/current/transaction-iso.html)

## Replication, partitioning and consistency

Replicas can move reads or support failover. Acknowledge a write, delay replica replay,
then read through the real routing policy. For read-your-writes, use the primary or a
replica known to have applied that write. A fixed sleep is a guess. For failover, specify
how much acknowledged data may be lost and how long recovery may take. Synchronous
acknowledgment can add latency or block writes when a required standby is unreachable.
During a network partition, say which operations require a single up-to-date view,
which can answer from local data, and how divergent writes will reconcile.
[PostgreSQL standby guarantees](https://www.postgresql.org/docs/current/warm-standby.html) · [Gilbert and Lynch on partitions](https://www.comp.nus.edu.sg/~gilbert/pubs/BrewersConjecture-SigAct.pdf)

Consider sharding for a demonstrated per-node write or storage limit. Replay the
hottest keys and range queries against a candidate shard key. Range placement helps
local scans but can concentrate sequential writes. Hash placement can spread distinct
keys while one hot key still overloads its owner. Consistent hashing can limit data
movement when membership changes. Estimate scatter across shards, cross-shard writes
and the cost of rebalancing or undoing the split. [MongoDB shard-key selection](https://www.mongodb.com/docs/manual/core/sharding-choose-a-shard-key/) · [Dynamo, §4.2](https://www.allthingsdistributed.com/files/amazon-dynamo-sosp2007.pdf)

## Traffic spikes, queues and retries

Use asynchronous acceptance only where the caller can wait for completion. Define
what is durable at acknowledgment and how the caller learns the outcome. When a
business write and publication must succeed together, an outbox can persist both the
change and the intent to publish in one transaction. Delivery can still repeat.
Reuse a caller-scoped key for the same intent. Commit deduplication with the local
effect, or pass the key to an external service that honors it and reconcile ambiguous
outcomes. Replay a crash after the effect and before acknowledgment. Observe the
effect count as well as the response. [Transactional outbox](https://docs.aws.amazon.com/prescriptive-guidance/latest/cloud-design-patterns/transactional-outbox.html) · [AWS on idempotent APIs](https://d1.awsstatic.com/builderslibrary/pdfs/making-retries-safe-with-idempotent-apis-malcolm-featonby.pdf)

Bound retries by an end-to-end deadline and attempt budget. Choose one retry layer,
retry transient failures only when replay is safe, and add backoff with jitter.
Use admission limits or shed lower-priority work when sustained arrivals exceed safe
downstream throughput. Track oldest-job age, completion rate and terminal failures.
Send persistent failures to a dead-letter queue and check that redrive preserves the original intent.
[AWS on retries](https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/) · [Google SRE on overload](https://sre.google/sre-book/handling-overload/)

For per-client admission, size a token bucket's refill rate for sustained load and its
depth for the burst the service can absorb. Expose throttling to the caller. For a
failing dependency, a circuit breaker can stop calls and probe for recovery. Exercise
the open and recovering states and observe which operations can still complete.
[API Gateway throttling](https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api-throttling.html) · [Azure circuit breaker pattern](https://learn.microsoft.com/en-us/azure/architecture/patterns/circuit-breaker)

**Worked decision.** Suppose a report service takes 120 jobs/s for 60 seconds. The
downstream system safely completes 80/s, and arrivals settle to 40/s. Starting empty
with similar job costs, a queue builds (120 − 80) × 60 = 2,400 jobs. It clears in
2,400 ÷ (80 − 40) = 60 seconds after the burst. The last burst arrival waits about
2,400 ÷ 80 = 30 seconds in FIFO order before service begins. If completion is promised
within 10 seconds, returning an immediate receipt still misses the promise. If callers
accept a minute and work is durably recorded, test the queue with that trace and
measure end-to-end completion, including retries. If normal arrivals reach 80/s,
the backlog never drains at this capacity. Reopen the choice or limit admission.
[AWS on queue backlogs](https://aws.amazon.com/builders-library/avoiding-insurmountable-queue-backlogs/)
