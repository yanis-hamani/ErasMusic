# Streaming analytics lab

## Selected use case

ErasMusic recommends potential friends and groups based on shared music tastes
and social connections. The analytics lab simulates a live stream of what
happens after a recommendation is shown: a user sees it, may click it, and
may then send a friend request or join a group. As events arrive, students can
compare click-through and conversion rates by recommendation method and see
whether items shown near the top of a list get more engagement.

The project has two data paths:

- **Neo4j, the NoSQL recommendation store**, models users, artists, songs,
  genres, and groups as nodes, with scored affinities, friendships, and tags
  as relationships. Cypher can follow those relationships to answer questions
  such as “who else likes this artist?” or “which groups match genres I
  like?” and return the path that explains a suggestion. The application
  queries this graph when generating recommendations.
- **Analytics PostgreSQL, the Kafka sink**, stores the recommendation
  interaction stream. An event ID primary key supports deduplication, and SQL
  aggregates are a good fit for counting events and comparing funnel rates by
  method, position, or time window. Grafana reads these stored rows.

The lab's events are synthetic: the CLI producer and the browser-based Load
Lab simulate behavior without calling the recommendation API. Their `sim_...`
IDs do not identify nodes in Neo4j. You can explore the seeded recommendation
graph and the stream independently.

## System architecture

```text
CLI producer or Load Lab
    |
    | key: session ID; value: JSON interaction
    v
Kafka (single KRaft broker/controller): user-interactions.v1 (8 partitions)
    |
    v
Analytics consumers (one shared group)
    |-- valid events ----> Analytics PostgreSQL <---- Grafana
    `-- invalid events --> Kafka: user-interactions.dlq (1 partition)

Application API <----> Neo4j (recommendation graph)
```

- **Kafka** buffers events so the producer can publish independently of
  database writes. In KRaft mode, Kafka controllers manage cluster metadata
  without ZooKeeper. In [Docker Compose](../docker-compose.yml), one Kafka
  process acts as both broker and controller; its one-member controller quorum
  listens at `kafka:29093`. Kafka clients use `kafka:19092` inside Compose and
  `localhost:9092` from the host.
- **`kafka-init`** explicitly creates both topics because automatic topic
  creation is disabled. `user-interactions.v1` has eight partitions and carries
  live interactions. `user-interactions.dlq` has one partition and holds
  rejected records for inspection. Both use replication factor one for local
  development.
- **The producer** writes UTF-8 JSON with the string representation of
  `sessionId` as the Kafka key. Events for a session go to the same partition
  and can be consumed in partition order. Kafka does not provide global
  ordering across the eight partitions.
- **The consumer** is a Python service. Its instances share the
  `erasmusic-analytics` group by default, so at most one member of that group
  consumes each partition at a time. It validates records, inserts valid
  events in PostgreSQL, and sends invalid records to the dead-letter topic.

## Run the lab from a fresh checkout

You need Git, Docker with the Compose plugin (`docker compose version`), and
access to the container image and Python package registries used by the build.
Run the commands from the repository root. Docker runs the application,
producer CLI, and database clients. Spotify credentials are optional. The
optional host autoscaler and smoke test require Python 3.11 or later.

1. Copy the example environment file and start the seeded application and
   analytics services:

   ```bash
   cp .env.example .env
   docker compose --profile analytics --profile seed up -d --build
   ```

   The `analytics` profile starts the KRaft broker, analytics PostgreSQL,
   eight fixed consumers, the Load Lab, and Grafana. The main stack starts
   Neo4j and its schema initialization; the `seed` profile loads the graph and
   application sample data, including the `demo` user. The analytics event
   table starts empty on a fresh stack. The producer is run separately.

   For a single-consumer lab, add `--scale analytics-consumer=1` to the startup
   command. To start with one consumer and enable autoscaling, use the same
   override and then run `./scripts/autoscale-consumers.py` on the host. Keep
   `KAFKA_CONSUMER_GROUP_ID=erasmusic-analytics` in autoscaling mode; the script
   monitors that group. See the [launch modes](../README.md#choose-a-consumer-launch-mode)
   for how to switch between them.

2. Check that the services and one-shot jobs are ready:

   ```bash
   docker compose --profile analytics --profile seed ps -a \
      kafka kafka-init neo4j neo4j-init neo4j-seed postgres-seed \
      analytics-postgres analytics-migrate analytics-consumer
   docker compose --profile analytics logs --tail=20 analytics-consumer
   ```

   Expect `kafka`, `neo4j`, and `analytics-postgres` to be healthy, the
   initialization and seed jobs listed above to exit with code `0`, and the
   configured number of consumers to be running with `consumer_started` and
   `partitions_assigned` messages in their logs. On a fresh broker the consumers
   can briefly log that the group coordinator is unavailable. Wait for the
   partition assignments and seed job completion before continuing. For the
   autoscaler, missing committed offsets can also mean `LAG` is not yet
   numeric. Run a fault-free **Quick** test from the
   [Load Lab](http://localhost:8080), wait for it to drain, and
   [check lag for each partition](#reflection-and-measuring-ingestion). The
   autoscaler logs `autoscaler_check_failed` and retries until it has numeric
   lag values.

3. Verify both topics created by `kafka-init`:

   ```bash
   for topic in user-interactions.v1 user-interactions.dlq; do
     docker compose --profile analytics exec kafka /opt/kafka/bin/kafka-topics.sh \
       --bootstrap-server kafka:19092 --describe --topic "$topic"
   done
   ```

   The output should report eight and one partitions respectively, each with
   replication factor one. To inspect the KRaft metadata quorum:

   ```bash
   docker compose --profile analytics exec kafka /opt/kafka/bin/kafka-metadata-quorum.sh \
     --bootstrap-server kafka:19092 describe --status
   ```

4. Run the default fault-free producer:

   ```bash
   docker compose --profile analytics --profile producer \
     run --rm --build analytics-producer
   ```

   This requests 100 events at a target rate of 20 events per second. Copy the
   `loadTestId` from the `load_test_started` line. The final
   `load_test_completed` line should report `producedEvents: 100`, meaning
   Kafka acknowledged all 100 sends.

5. Connect to the analytics database to verify that the consumer stored the
   events. The command uses the database name and user configured in the
   container:

   ```bash
   docker compose --profile analytics exec analytics-postgres \
     sh -c 'exec psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
   ```

   In `psql`, replace `PASTE_LOAD_TEST_ID_HERE` with the UUID from the producer
   and run:

   ```sql
   \set run_id 'PASTE_LOAD_TEST_ID_HERE'
   SELECT count(*) AS stored_events
   FROM interaction_events
   WHERE load_test_id = :'run_id'::uuid;
   ```

   Expect `100` after the consumer catches up. If the count is still
   increasing, run the `SELECT` again after a few seconds. Keep the `psql`
   session open for the queries below, or type `\q` to exit.

   To try the browser instead, open the [Load Lab](http://localhost:8080). Its
   **Quick** preset sends 10,000 messages at a target of 1,000 per second,
   using 100 virtual users. The [README preset table](../README.md#browser-based-load-testing)
   lists the browser's other settings.

## How the code works

### Producer and message format

[`analytics_producer/main.py`](../analytics_producer/main.py) parses the CLI
options and prints the run UUID and acknowledgement summary.
[`generator.py`](../analytics_producer/generator.py) chooses a virtual user and
a recommendation method. For each journey it emits an impression, then uses
the configured probabilities to decide whether to emit a click and, if there
was a click, a conversion. A friend recommendation converts on
`friend_request_sent`; a group recommendation converts on `group_joined`. Each
journey shares a `sessionId` and `recommendationId`, while individual events
have distinct `eventId` values. The behavior seed repeats the random choices
for a given configuration; UUIDs and timestamps are generated afresh.

An example Kafka value for an impression:

```json
{
  "eventId": "c3649e3b-75e2-40fd-8eee-547a5d24437b",
  "eventType": "recommendation_impression",
  "occurredAt": "2026-01-15T12:00:00.123456+00:00",
  "loadTestId": "2eff850a-e76b-4d01-9a9f-e0e7e38e6c11",
  "sessionId": "c31ed117-0826-4668-943e-b12454c168aa",
  "userId": "sim_user_0001",
  "recommendationId": "91357ce6-4e8c-498d-ac88-f7af3f06b77c",
  "targetType": "group",
  "targetId": "sim_group_000001",
  "recommendationType": "groups_by_genres",
  "reasonId": "sim_genre_0017",
  "position": 3
}
```

`occurredAt` is the event time, `loadTestId` identifies the generated run,
`targetType` and `targetId` identify the suggestion, `reasonId` records why it
was shown, and `position` is its one-based rank. The Kafka key for the example
is `c31ed117-0826-4668-943e-b12454c168aa`; it is sent separately from the value.

[`runtime.py`](../analytics_producer/runtime.py) schedules sends at the target
rate and counts them only after Kafka acknowledges them. It is also used by
the Load Lab. The producer uses `acks=all` with Kafka producer idempotence.
Optional fault injection replaces planned messages with a copy of the last
valid event or with malformed JSON, without increasing the message count.

### Consumer and storage

1. [`analytics_consumer/main.py`](../analytics_consumer/main.py) polls the topic
   in batches with automatic offset commits disabled.
2. [`processor.py`](../analytics_consumer/processor.py) validates each JSON
   value against [`InteractionEvent`](../analytics_consumer/models.py), which
   checks field names, UUIDs, timezone-aware event times, and conversion
   targets, among other rules. `loadTestId` is optional at this boundary. For
   invalid records the processor publishes an envelope containing the error,
   original payload, and source topic, partition, and offset to the
   dead-letter topic.
3. [`repository.py`](../analytics_consumer/repository.py) maps camel-case
   message fields to SQL columns and inserts the valid batch in one
   PostgreSQL transaction. `ON CONFLICT (event_id) DO NOTHING` keeps the
   original row when an event ID is seen again.
   [`interaction_events`](../scripts/analytics-psql-init/0-schema.sql) also
   records `persisted_at` and indexes time, run, session, and recommendation
   fields used for analysis.
4. The consumer commits the next source offset for each partition only after
   the inserts and dead-letter sends succeed. If a write or the offset commit
   fails, the process exits, Compose restarts it, and Kafka may redeliver the
   uncommitted records. For a test of duplicate and malformed messages, see the
    [analytics smoke test instructions](../README.md#verify-the-analytics-stack).

### Configuration

| Setting | Compose or CLI default |
|---|---|
| `KAFKA_BOOTSTRAP_SERVERS` | `kafka:19092` inside Compose |
| `KAFKA_INTERACTION_TOPIC`, `KAFKA_INTERACTION_DLQ_TOPIC` | `user-interactions.v1`, `user-interactions.dlq` |
| `KAFKA_CONSUMER_GROUP_ID` | `erasmusic-analytics`; fixed-count consumers can override it in `.env`, but the autoscaler monitors the default group |
| `ANALYTICS_CONSUMER_BATCH_SIZE`, `ANALYTICS_CONSUMER_BATCH_TIMEOUT_MS` | At most 500 records per poll and up to 1,000 ms waiting for records; override in `.env` |
| `ANALYTICS_POSTGRES_*` | Host `analytics-postgres`, port `5432` inside Compose; user, database, and password in `.env` |
| `NEO4J_PASSWORD` | Neo4j password from `.env`; database user is `neo4j` |
| Producer CLI | `--events 100`, `--events-per-second 20`, `--virtual-users 10`, `--click-probability 0.25`, `--conversion-probability 0.10`, `--seed 42`; duplicate and malformed probabilities default to zero |

## Query the data

### PostgreSQL: evaluate the generated funnel

Run these queries in the same `psql` session where you set `run_id`. Each query
filters by that UUID, so older runs do not affect the results.

**1. Which recommendation methods get clicks and conversions?**

```sql
WITH funnel AS (
    SELECT recommendation_type,
           count(*) FILTER (WHERE event_type = 'recommendation_impression') AS impressions,
           count(*) FILTER (WHERE event_type = 'recommendation_clicked') AS clicks,
           count(*) FILTER (
               WHERE event_type IN ('friend_request_sent', 'group_joined')
           ) AS conversions
    FROM interaction_events
    WHERE load_test_id = :'run_id'::uuid
    GROUP BY recommendation_type
)
SELECT recommendation_type, impressions, clicks, conversions,
       round(100.0 * clicks / NULLIF(impressions, 0), 2) AS click_through_pct,
       round(100.0 * conversions / NULLIF(impressions, 0), 2) AS conversion_pct
FROM funnel
ORDER BY impressions DESC, recommendation_type;
```

Expect one row per method seen in the run. Both rates are percentages of
impressions, so the raw counts help compare methods with different exposure.
For a fault-free run, conversions cannot exceed clicks, and clicks cannot
exceed impressions for a method.

**2. Which positions get the highest click-through rate?**

```sql
WITH engagement AS (
    SELECT position,
           count(*) FILTER (WHERE event_type = 'recommendation_impression') AS impressions,
           count(*) FILTER (WHERE event_type = 'recommendation_clicked') AS clicks
    FROM interaction_events
    WHERE load_test_id = :'run_id'::uuid
    GROUP BY position
)
SELECT position, impressions, clicks,
       round(100.0 * clicks / impressions, 2) AS click_through_pct
FROM engagement
WHERE impressions > 0
ORDER BY click_through_pct DESC, impressions DESC, position;
```

Expect one row for each position with an impression. Treat a high rate with
few impressions as a small sample. The generator assigns position randomly;
this measures the simulated run and does not establish a real ranking effect.

For a live view, open [Grafana](http://localhost:3000), sign in with
`GRAFANA_ADMIN_USER` and `GRAFANA_ADMIN_PASSWORD` from `.env`, and select the run
UUID in the **Load test** filter. Adjust the time range if the run is older
than the default 15-minute window.

### Neo4j: inspect why a recommendation is possible

Open [Neo4j Browser](http://localhost:7474) and connect to
`bolt://localhost:7687` as `neo4j` using `NEO4J_PASSWORD` from `.env`. Run the
following queries after `neo4j-seed` has completed. They query the seeded
graph, so they do not depend on the analytics run ID.

**1. Which potential friends share a favorite artist with `demo`?**

```cypher
MATCH (demo:User {username: 'demo'})-[mine:TOP_ARTIST]->(artist:Artists)
      <-[theirs:TOP_ARTIST]-(candidate:User)
WHERE mine.shortTermScore > 0 AND theirs.shortTermScore > 0
  AND candidate <> demo
  AND NOT EXISTS { MATCH (demo)-[:FRIENDS_WITH]-(candidate) }
RETURN candidate.username AS candidate, artist.name AS sharedArtist,
       mine.shortTermScore AS demoScore, theirs.shortTermScore AS candidateScore
ORDER BY demoScore DESC, candidateScore DESC, candidate, sharedArtist
LIMIT 10;
```

Each row gives a candidate and the shared artist that explains the suggestion.
A candidate may appear more than once if they share several artists.

**2. Which unjoined groups match genres `demo` likes?**

```cypher
MATCH (demo:User {username: 'demo'})-[preference:TOP_ARTIST]->(:Artists)
      -[:RELATED_TO]->(genre:Genre)<-[:TAGGED_WITH]-(suggestion:Group)
WHERE preference.shortTermScore > 0
  AND NOT EXISTS { MATCH (demo)-[:PARTS_OF]->(suggestion) }
RETURN suggestion.name AS groupName, genre.name AS matchingGenre,
       sum(preference.shortTermScore) AS genreAffinity
ORDER BY genreAffinity DESC, groupName, matchingGenre
LIMIT 10;
```

Each row shows a group and one matching genre, ranked by `demo`'s combined
short-term affinity for artists in that genre.

## Reflection and measuring ingestion

- **Implementation challenges.** The producer had to generate a meaningful
  funnel while preserving session order and stopping at exactly the requested
  message count. The consumer had to keep malformed records from blocking
  progress while making retries safe. The session key, dead-letter topic,
  explicit offset commits, and event-ID constraint address those requirements.
- **Strengths and limitations.** Kafka absorbs bursts and lets consumers catch
  up independently. Keeping event writes in PostgreSQL lets the graph focus
  on relationship traversals while SQL aggregates measure the funnel.
  The stores are queried separately: interaction events do not change the
  recommendation graph, and the synthetic run cannot measure how real users
  respond to Neo4j-backed recommendations.
- **Scalability and performance.** The eight source partitions offer at most
  eight useful consumers in one group. An uneven distribution of session keys
  can leave some consumers busier than others. Scaling rebalances partitions
  and adds concurrent database writes, so gains depend on the broker, the
  database, and the machine. Batches reduce database round trips, while queued
  events and index maintenance can add delay. The local single broker and
  replica demonstrate partitioning without broker failover.
- **Consistency.** Kafka acknowledgement means the record reached the broker;
  PostgreSQL may still be catching up. Consumer processing is at least once:
  a crash between database commit and offset commit can replay the batch.
  Stored event IDs remain unique, but a dead-letter record may be published
  again on replay. Kafka and PostgreSQL do not share one transaction.

To reproduce the one-consumer setup used in the example below, stop the
autoscaler if it is running and set the running analytics stack to one worker:

```bash
docker compose --profile analytics up -d --no-deps \
  --scale analytics-consumer=1 analytics-consumer
```

Wait for the partition assignments, then run the default 100-event CLI load
followed by a larger one with faults still disabled:

```bash
docker compose --profile analytics --profile producer run --rm analytics-producer \
  --events 10000 --events-per-second 500 --virtual-users 200 --seed 42
```

Compare these signals for the same run:

1. **Target and acknowledged rates.** `--events-per-second` is the requested
   scheduling rate. Divide the producer's `producedEvents` by `durationSeconds`
   for its observed average Kafka acknowledgement rate.
2. **Consumer lag.** Run the following in a second terminal during the test
   and after it ends. `LAG` counts records between the consumer group's
   committed offset and the broker's log end for each partition. A growing gap
   means the consumer is falling behind; wait for it to drain before checking
   final counts. If you changed the consumer group in `.env`, use that name in
   the command.

   ```bash
   docker compose --profile analytics exec kafka /opt/kafka/bin/kafka-consumer-groups.sh \
     --bootstrap-server kafka:19092 --describe --group erasmusic-analytics
   ```

3. **Database ingestion and latency.** Set `run_id` to the new UUID in `psql`
   and count persisted rows by second. These buckets show when PostgreSQL
   recorded the events, including catch-up after the producer finishes.

   ```sql
   SELECT date_trunc('second', persisted_at) AS stored_second,
          count(*) AS stored_events
   FROM interaction_events
   WHERE load_test_id = :'run_id'::uuid
   GROUP BY stored_second
   ORDER BY stored_second;
   ```

   Seconds without rows are omitted. `persisted_at` is PostgreSQL's transaction
   timestamp, so a batch can share the same timestamp; the buckets are an
   approximation of insert throughput. Grafana's **p95 persistence latency**
   uses `persisted_at - occurred_at` for the selected run and time window. Its
   **Events per second** panel groups by `occurred_at`, which is why the SQL
   above is useful when comparing event generation with database ingestion.

In a previous local run on Linux with 12 logical CPUs, about 14 GiB of RAM, and
one consumer, the 10,000-event test targeted 500 events/s. Kafka acknowledged
about 500 events/s and PostgreSQL stored all 10,000 rows, with 499–504 rows per
full one-second bucket between the partial first and last buckets. One lag
sample during the run showed 16 records; the post-run sample showed zero.
The run's p95 persistence latency was 9.38 ms.

Report the target rate, observed acknowledgement rate, stored row count,
lag, and p95 latency together with the consumer count and machine used. A
configured load preset is a test input; sustainable throughput depends on
whether lag stays bounded at that rate.
