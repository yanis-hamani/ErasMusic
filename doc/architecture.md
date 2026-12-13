# ErasMusic architecture

ErasMusic is an asynchronous FastAPI application backed by PostgreSQL and
Neo4j. PostgreSQL stores transactional application data; Neo4j stores the
social and music graph used for discovery and recommendations.

## System overview

```mermaid
flowchart LR
    Client[API client] -->|HTTP :8000| API[FastAPI / Uvicorn]
    API -->|asyncpg| PostgreSQL[(PostgreSQL)]
    API -->|Neo4j driver| Neo4j[(Neo4j)]
    API -->|OAuth and Web API| Spotify[Spotify]
    Browser[Load Lab browser] -->|REST and polling| LoadControl[Load-control FastAPI]
    LoadControl -->|run metadata| Analytics[(Analytics PostgreSQL)]
    LoadControl -->|shared producer runtime| Kafka[(Kafka)]
    Producer[CLI event producer] -->|interaction events| Kafka
    Kafka -->|consumer group| Consumer[Analytics consumers]
    Consumer --> Analytics
    Grafana[Grafana] -->|SQL queries| Analytics
    PostgreSQL --> PGVolume[(postgres_data)]
    Neo4j --> NeoVolume[(neo4j_data)]
```

| Component | Responsibility |
|---|---|
| FastAPI | HTTP routing, validation, authentication and OpenAPI documentation |
| PostgreSQL | Users, refresh tokens, chats, messages, OAuth state and encrypted Spotify credentials |
| Neo4j | Friendships, groups, imported music catalog, affinities and recommendations |
| Spotify | Optional OAuth identity, top tracks/artists and live catalog search |
| Kafka | Durable, partitioned stream of recommendation interaction events |
| Analytics producer | Generates configurable, correlated recommendation funnels for demonstrations |
| Load control | Local browser UI and REST API for persistent, stoppable load tests |
| Analytics PostgreSQL | Interaction events isolated from transactional data |
| Grafana | Dashboards backed by the analytics PostgreSQL datasource |
| Dishka | Creates application-scoped database connections and request-scoped services/repositories |
| Docker Compose | Runs the API and databases, applies schemas and optionally loads sample data |

## Docker architecture

The Compose stack contains these services:

| Service | Lifecycle |
|---|---|
| `postgres` | Persistent PostgreSQL 16 instance; applies `scripts/psql-init/` when its volume is first created |
| `neo4j` | Persistent Neo4j instance with HTTP and Bolt interfaces |
| `neo4j-init` | One-shot service that waits for Neo4j and applies uniqueness constraints |
| `api` | Builds the Python image and starts Uvicorn after PostgreSQL is healthy and Neo4j initialization succeeds |
| `postgres-seed`, `neo4j-seed` | Optional one-shot services enabled by the `seed` profile |
| `kafka` | Optional single-node KRaft broker enabled by the `analytics` profile |
| `kafka-init` | One-shot service that creates the interaction and dead-letter topics |
| `analytics-consumer` | Independently scalable consumer group that validates and stores interaction events |
| `analytics-producer` | Manual one-shot service enabled by the `producer` profile |
| `analytics-postgres` | Separate persistent PostgreSQL 16 instance for event analytics |
| `analytics-migrate` | One-shot service that idempotently applies analytics migrations to new or existing volumes |
| `load-control` | Persistent load-test REST API and static browser UI bound to localhost port 8080 |
| `grafana` | Analytics UI with its PostgreSQL datasource provisioned at startup |

Database files are stored in named volumes. The API source and tests are bind
mounted for development, and Uvicorn runs with automatic reload. Database and
secret values are provided through environment variables.

The analytics services are opt-in. Enabling the `analytics` Compose profile
starts Kafka, analytics PostgreSQL, and Grafana alongside the normal stack.
The [streaming analytics lab](streaming.md) walks through these services from
startup to querying the stored events and the separate recommendation graph.
Kafka advertises `kafka:19092` to containers and `localhost:9092` to host-side
tools. Automatic topic creation is disabled; `kafka-init` idempotently creates
`user-interactions.v1` with eight partitions and `user-interactions.dlq` with
one partition. Both use replication factor one for this local demonstration.

Analytics PostgreSQL initializes `interaction_events` from
`scripts/analytics-psql-init/`. The `analytics-migrate` service applies the
idempotent files in `scripts/analytics-migrations/` after the database is
healthy, including `load_test_runs` and its partial unique index that permits
only one pending, running, or stopping row. This runs for both fresh and
existing analytics volumes. Event, session, recommendation, and load-test
identifiers provide the correlation required for recommendation funnels.
Grafana reads this database through the provisioned `ErasMusic Analytics`
datasource. Kafka, analytics PostgreSQL, and Grafana each use a named volume.

All `analytics-consumer` instances join the group configured by
`KAFKA_CONSUMER_GROUP_ID` (`erasmusic-analytics` by default). Each instance
validates camel-case JSON events and inserts batches of up to 500 records by
default. `ON CONFLICT DO NOTHING` makes replayed event IDs idempotent.
Compose starts eight consumer replicas by default, one for each source
partition. The service has neither a fixed container name nor a published host
port, so `scripts/scale-consumers.sh` can change the count from one to eight and
list the running containers. The [launch modes](../README.md#choose-a-consumer-launch-mode)
show how to start with a single fixed consumer or with one consumer and the
host-side autoscaler.

The host-side `scripts/autoscale-consumers.py` requires Python 3.11 or later.
It checks total lag for `erasmusic-analytics` approximately every ten seconds
and does not read the consumer group's `.env` override. It skips a check when
Kafka reports an unavailable lag value. Lag above 5,000 adds one
instance. Lag below 500 for a continuous 60-second window removes one instance.
Counts are clamped from one through eight, and a 30-second cooldown limits
rebalances. The autoscaler invokes the same scaling script, skipping
dependency startup when a consumer is already running. Docker control remains
on the host; no service mounts the Docker socket.

Malformed events are wrapped with their source topic, partition, and offset and
published to the dead-letter topic. Source offsets are committed only after
both dead-letter publishing and the PostgreSQL transaction succeed. A runtime
database or dead-letter failure therefore exits the process without committing;
Compose restarts it and Kafka redelivers the batch.

The `analytics-producer` creates a unique load-test identifier and generates
ordered impression, click, and conversion journeys. Messages use the session ID
as their Kafka key so all events from one simulated session remain in partition
order. Event count, rate, virtual users, click probability, conversion
probability, and random seed are configurable from its command line. The
producer also supports deterministic duplicate and malformed-message
replacement probabilities. The producer is never part of normal analytics
startup.

The `load-control` service reuses that producer runtime behind a second FastAPI
application. Its static, vanilla-JavaScript UI calls `POST /api/load-tests`,
polls `GET /api/load-tests` once per second, reads individual runs with
`GET /api/load-tests/{id}`, and requests graceful shutdown through
`POST /api/load-tests/{id}/stop`. It is exposed only on `127.0.0.1:8080` and has
no authentication because it is a local development control surface.

Run metadata moves through `pending`, `running`, and optionally `stopping`
before reaching `completed`, `stopped`, or `failed`. A stop event prevents the
runtime from scheduling additional messages; already scheduled sends are
drained and counted only after Kafka acknowledges them. Progress and event
counts are periodically persisted in analytics PostgreSQL, while the displayed
stored count is calculated from `interaction_events` for the same load-test ID.
On startup, `load-control` marks any rows left active by a previous process as
`interrupted`. During an orderly container shutdown it first requests the same
graceful drain and only cancels the task after its 30-second internal timeout.
The database constraint and in-process lock jointly enforce one active run.

Grafana provisions both its PostgreSQL datasource and the source-controlled
`ErasMusic Analytics` dashboard at startup. The dashboard is read-only, opens as
the Grafana home page after authentication, refreshes every five seconds, and
supports filtering every panel by load-test ID and time range.

## API layers

```mermaid
flowchart LR
    Request[HTTP request] --> Router
    Router --> Service
    Service --> Repository
    Repository --> Database[(PostgreSQL or Neo4j)]
    Models[Pydantic models] -. validation and response types .-> Router
    Models -. domain data .-> Service
    Dishka[Dishka container] -. injects .-> Router
```

| Layer | Location | Responsibility |
|---|---|---|
| Model | `app/models/` | Pydantic request, response and internal data structures |
| Repository | `app/repositories/` | SQL and Cypher queries, with database results converted into models |
| Service | `app/services/` | Business rules, authorization decisions, pagination and transaction orchestration |
| Router | `app/routers/` | Paths, HTTP methods, query parameters, authentication dependencies and status codes |

Routers do not query databases directly. Dishka injects request-scoped services
and repositories. The PostgreSQL pool and Neo4j driver are application-scoped
and are opened and closed with the FastAPI application.

Some operations span both databases. Registration creates a PostgreSQL user and
its Neo4j `User`; group operations synchronize a Neo4j membership with the
linked PostgreSQL chat; qualifying chat activity updates Neo4j closeness. These
workflows keep the PostgreSQL transaction open until the Neo4j operation
succeeds. There is no distributed transaction coordinator, so PostgreSQL and
Neo4j remain separate consistency boundaries.

Spotify synchronization is another cross-store workflow. PostgreSQL claims a
sync and stores its final status, while one Neo4j write transaction replaces
all three periods of music affinity. A graph failure leaves the previous graph
state intact and records the failed attempt in PostgreSQL. Spotify catalog
search is read-through only and does not write either database.

## PostgreSQL schema

```mermaid
erDiagram
    USERS ||--o{ REFRESH_TOKENS : owns
    USERS ||--o| SPOTIFY_CONNECTIONS : links
    USERS ||--o{ SPOTIFY_OAUTH_STATES : authorizes
    USERS ||--o{ CHAT_PARTICIPANTS : joins
    CHATS ||--o{ CHAT_PARTICIPANTS : contains
    USERS ||--o{ CHAT_MESSAGES : sends
    CHATS ||--o{ CHAT_MESSAGES : contains

    USERS {
        varchar id PK
        varchar username UK
        varchar email UK
        varchar password_hash
        text avatar_url
        text bio
    }
    REFRESH_TOKENS {
        varchar token_hash PK
        varchar user_id FK
        timestamptz created_at
    }
    SPOTIFY_CONNECTIONS {
        varchar user_id PK,FK
        varchar spotify_user_id UK
        text access_token_encrypted
        text refresh_token_encrypted
        timestamptz access_token_expires_at
        text scopes
        timestamptz connected_at
        timestamptz last_successful_sync_at
        timestamptz sync_started_at
        text last_sync_error
        boolean reconnect_required
    }
    SPOTIFY_OAUTH_STATES {
        varchar state_hash PK
        varchar user_id FK
        timestamptz expires_at
        timestamptz created_at
    }
    CHATS {
        varchar id PK
        enum type
        timestamptz created_at
        date last_closeness_activity_date
    }
    CHAT_PARTICIPANTS {
        varchar chat_id PK,FK
        varchar user_id PK,FK
    }
    CHAT_MESSAGES {
        varchar id PK
        varchar chat_id FK
        varchar sender_id FK
        text message
        timestamptz created_at
    }
```

- `chats.type` is either `direct` or `group`.
- `last_closeness_activity_date` prevents more than one closeness increase per
  direct chat and UTC day.
- Triggers enforce at most two direct-chat participants, require message
  senders to be participants, and remove invalid chats after membership removal.
- Foreign keys cascade chat, participant and token cleanup where appropriate.
- Spotify access and refresh tokens are encrypted with a dedicated Fernet key.
  OAuth state is stored only as a SHA-256 hash, expires after ten minutes and is
  deleted on first use.
- `sync_started_at` is a short-lived synchronization claim. Only
  `last_successful_sync_at` satisfies the once-per-UTC-day login guard; failures
  remain eligible for a later login attempt.

## Neo4j schema

```mermaid
flowchart LR
    U1[User] -->|REQUESTED_FRIENDSHIP| U2[User]
    U1 ---|FRIENDS_WITH| U2
    U1 -->|LISTEN_TO| Song
    U1 -->|TOP_ARTIST| Artist[Artists]
    Song -->|PERFORMED_BY| Artist[Artists]
    Song -->|RELATED_TO| Genre
    Artist -->|RELATED_TO| Genre
    U1 -->|PARTS_OF| Group
    Group -->|TAGGED_WITH| Artist
    Group -->|TAGGED_WITH| Genre
```

| Element | Important properties |
|---|---|
| `User` | `psqlId`, `username` |
| `Group` | `id`, `psqlChatId`, `ownerId`, `name`, `description` |
| `Song` | `id`, `title`, `coverURL`, `spotifyURL` |
| `Artists` | `id`, `name`, `profilePicture`, `spotifyURL` |
| `Genre` | `id`, `name`, `normalizedName` |
| `FRIENDS_WITH` | `closeness`, `closenessUpdatedAt` |
| `REQUESTED_FRIENDSHIP` | `requestId`, `pairKey`, `status`, `createdAt` |
| `LISTEN_TO` | `shortTermScore`, `mediumTermScore`, `longTermScore` |
| `TOP_ARTIST` | `shortTermScore`, `mediumTermScore`, `longTermScore` |
| `PARTS_OF` | `role`, `joinedAt` |

`User.psqlId` references the logical PostgreSQL user, while
`Group.psqlChatId` identifies the group's PostgreSQL chat. Neo4j constraints
make these identifiers, entity IDs and friendship-request identifiers unique.
Spotify song and artist IDs are used as graph IDs. Genre IDs are stable hashes
of normalized names, and `Genre.normalizedName` is unique so differently cased
copies converge on the same node. Imported ranks 1 through 50 become scores 50
through 1. Each period is replaced in full, then affinity relationships with no
remaining positive period are removed.

Disconnecting Spotify removes the user's `LISTEN_TO` and `TOP_ARTIST`
relationships. Shared `Song`, `Artists`, and `Genre` nodes remain in the catalog
for other users and seeded data.
