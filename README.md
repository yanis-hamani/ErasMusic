# ErasMusic

ErasMusic is a social media platform that lets you meet new people through shared musical tastes.

## Documentation

- [Architecture](doc/architecture.md)
- [Functional behavior](doc/functional.md)
- [Streaming analytics lab](doc/streaming.md)

## Quick start

1. Create your local environment file:

   ```bash
   cp .env.example .env
   ```

   The example values are suitable for local development. Change them if the
   project will run outside your machine. Spotify variables may remain empty
   when the optional integration is not needed.

2. Choose one startup mode.

   **Start with empty databases:**

   ```bash
   docker compose up -d --build
   ```

   **Start with sample data** (recommended when exploring the API):

   ```bash
   docker compose --profile seed up -d --build
   docker compose logs -f postgres-seed neo4j-seed
   ```

   Wait for both seed services to report that seeding is complete.

   The sample dataset contains a stable account with listening activity,
   friendships, chats, and recommendation data:

   - Username: `demo`
   - Email: `demo@example.com`
   - Password: `StrongPassword123`

3. Verify the API and both databases:

   ```bash
   curl http://localhost:8000/health
   ```

   A successful response reports both PostgreSQL and Neo4j as connected.

### Optional analytics infrastructure

For a complete walkthrough with example events, SQL and Cypher queries, and
ingestion measurements, see the [streaming analytics lab](doc/streaming.md).

#### Choose a consumer launch mode

The `analytics` profile starts Kafka, analytics PostgreSQL, the Load Lab, and
Grafana alongside the application. Choose one of these commands from the
repository root:

**Eight fixed consumers (default):**

```bash
docker compose --profile analytics up -d --build
```

**One fixed consumer:**

```bash
docker compose --profile analytics up -d --build --scale analytics-consumer=1
```

**Autoscaling (start with one consumer):**

```bash
docker compose --profile analytics up -d --build --scale analytics-consumer=1 \
  && ./scripts/autoscale-consumers.py
```

The host autoscaler requires Python 3.11 or later and monitors
`erasmusic-analytics`. Leave `KAFKA_CONSUMER_GROUP_ID` at that value when using
autoscaling. Fixed-count consumers can use a different group.

On a fresh broker, the autoscaler may log `autoscaler_check_failed` until the
group has committed offsets for all eight partitions. Run a fault-free **Quick**
test in the Load Lab and wait for it to drain. The autoscaler retries on the
next check. To check for numeric lag on each partition, see
[measuring ingestion](doc/streaming.md#reflection-and-measuring-ingestion).

`Ctrl+C` stops the foreground autoscaler and leaves the containers at their
current count. Stop it before switching to a fixed-count mode. The launch
command without `--scale` sets the count back to eight.

Check how many consumers are running:

```bash
docker compose --profile analytics ps --status running analytics-consumer
```

The profile provisions the following resources automatically:

- the eight-partition Kafka topic `user-interactions.v1`;
- the single-partition dead-letter topic `user-interactions.dlq`;
- the `interaction_events` table and its analytics indexes;
- the persistent `load_test_runs` history and one-active-run constraint;
- analytics consumers sharing one group (`erasmusic-analytics` by default);
- a Grafana PostgreSQL datasource named `ErasMusic Analytics`;
- a source-controlled funnel dashboard configured as Grafana's home page;
- the browser-based ErasMusic Load Lab for starting and stopping test runs.

Kafka is available to host-side tools at `localhost:9092` and to Compose
services at `kafka:19092`. The separate analytics database is available at
`localhost:5433`, the Load Lab is available at <http://localhost:8080>, and
Grafana is available at <http://localhost:3000>.
After signing in, Grafana opens the provisioned `ErasMusic Analytics` dashboard
without requiring datasource or panel configuration. It refreshes every five
seconds and initially displays the last fifteen minutes.

#### Browser-based load testing

Open <http://localhost:8080> after starting the analytics profile. The Load Lab
offers these presets:

| Preset | Total messages | Target events/s | Virtual users | Target duration |
|---|---:|---:|---:|---:|
| Quick (default) | 10,000 | 1,000 | 100 | 10 s |
| Normal | 150,000 | 5,000 | 500 | 30 s |
| Stress | 600,000 | 15,000 | 1,000 | 40 s |

You can also enter a custom message count, target rate, virtual-user count,
funnel probabilities, and deterministic behavior seed. Limits are 1,000,000
messages, 50,000 events per second, and 10,000 virtual users. Only one load test
can be active at a time.

The active-run view polls once per second and shows Kafka acknowledgements,
events already stored in analytics PostgreSQL, actual throughput, elapsed time,
and the acknowledged event mix. **Stop gracefully** prevents new messages from
being scheduled and waits for in-flight Kafka acknowledgements before marking
the run stopped. Run history remains available after container recreation.
Each run includes a Grafana link filtered by its `loadTestId`.

Advanced controls can replace generated messages with duplicates or malformed
JSON. Duplicate messages reuse an event ID and exercise the consumer's
idempotent insert path. Malformed messages exercise the dead-letter path. These
replacements do not change the exact number of Kafka messages requested.

Verify the topic configuration with:

```bash
docker compose --profile analytics exec kafka \
  /opt/kafka/bin/kafka-topics.sh \
  --bootstrap-server kafka:19092 \
  --describe \
  --topic user-interactions.v1
```

Follow the consumer's structured logs with:

```bash
docker compose --profile analytics logs -f analytics-consumer
```

#### Adjust the consumer count on a running stack

Use the scaling script to set a fixed count between one and eight:

```bash
./scripts/scale-consumers.sh --no-deps 4
```

The script displays the active consumers, and Kafka reassigns the eight
partitions across the group. Use `--no-deps` when the analytics stack is
already running to skip starting its dependencies again.

In [autoscaling mode](#choose-a-consumer-launch-mode), the autoscaler checks
total `erasmusic-analytics` consumer-group lag approximately every ten seconds.
Lag above 5,000 adds one consumer, while lag below 500 continuously for 60
seconds removes one. Consumer counts remain between one and eight, and every
scaling operation starts a 30-second cooldown to limit rebalances. Run one
diagnostic observation with `./scripts/autoscale-consumers.py --once`; it
applies a scaling change if the policy requires one.

The autoscaler runs on the host and calls Docker Compose commands; the Docker
socket is never mounted into a container. Failed checks are logged and retried
at the next interval.

#### Command-line producer

The CLI defaults to 100 events at 20 events per second with behavior seed `42`.
The browser's **Quick** preset uses the settings in
[Browser-based load testing](#browser-based-load-testing).

```bash
docker compose \
  --profile analytics \
  --profile producer \
  run --rm analytics-producer
```

The producer prints its `loadTestId`, which is available in the Grafana
dashboard's **Load test** selector after the consumer stores the events. Every
click follows an impression and every conversion follows a click with the same
session and recommendation context.

Customize a run with:

```bash
docker compose \
  --profile analytics \
  --profile producer \
  run --rm analytics-producer \
  --events 10000 \
  --events-per-second 500 \
  --virtual-users 200 \
  --click-probability 0.30 \
  --conversion-probability 0.15 \
  --duplicate-probability 0.02 \
  --malformed-probability 0.01 \
  --seed 42
```

The producer is a manual one-shot service and never generates events during a
normal analytics stack startup.

#### Verify the analytics stack

Verify the analytics schema with:

```bash
docker compose --profile analytics exec analytics-postgres \
  sh -c 'exec psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "\d interaction_events"'
```

The analytics PostgreSQL, Kafka, and Grafana data use named volumes and survive
normal container recreation. As with the application databases,
`docker compose down -v` explicitly deletes them.

After the analytics stack is healthy, run the end-to-end consumer smoke test
with Python 3.11 or later on the host:

```bash
python3 scripts/smoke-test-analytics-consumer.py
```

It publishes one valid event twice and one malformed event, then verifies that
PostgreSQL contains one idempotent row and that Kafka retained the malformed
event in the dead-letter topic.

## Optional Spotify setup

1. In the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard),
   choose **Create app** and enter a name and description.
2. Add this redirect URI exactly as written:

   ```text
   http://127.0.0.1:8000/spotify/callback
   ```

3. Accept the Developer Terms of Service and save. On the app overview, copy
   the **Client ID** and use **View client secret** to get the **Client Secret**.
4. Generate a dedicated Fernet key. Do not reuse `SECRET_KEY`:

   ```bash
   python -c "import base64, secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"
   ```

5. Set the following values in your local `.env`:

   ```dotenv
   SPOTIFY_CLIENT_ID=your-dashboard-client-id
   SPOTIFY_CLIENT_SECRET=your-dashboard-client-secret
   SPOTIFY_REDIRECT_URI=http://127.0.0.1:8000/spotify/callback
   SPOTIFY_TOKEN_ENCRYPTION_KEY=the-generated-fernet-key
   ```

The redirect URI must match the Dashboard value exactly, including scheme,
host, port and path. New apps start on Spotify's
[Personal tier](https://developer.spotify.com/personal/documentation/web-api/concepts/access-tiers).
The app owner needs Spotify Premium and can add up to five other Spotify users
under **User Management** in the Dashboard.

After logging in to ErasMusic, call `GET /spotify/connect` with the access token
and open the returned `authorizationUrl`. Spotify redirects to the callback,
which stores encrypted credentials and attempts the initial import. Connection
status and any synchronization error are available from `GET /spotify/status`.
See `/docs` for all Spotify routes.

## Service URLs

| Service | Address |
|---|---|
| Swagger UI | <http://localhost:8000/docs> |
| ReDoc | <http://localhost:8000/redoc> |
| Health check | <http://localhost:8000/health> |
| Load Lab | <http://localhost:8080> |
| Grafana | <http://localhost:3000> |
| Kafka | `localhost:9092` |
| Neo4j Browser | <http://localhost:7474> |
| PostgreSQL | `localhost:5432` |
| Analytics PostgreSQL | `localhost:5433` |
| Neo4j Bolt | `bolt://localhost:7687` |

Neo4j Browser credentials:

- Username: `neo4j`
- Password: the `NEO4J_PASSWORD` value in `.env`
- Connection URL: `bolt://localhost:7687`

PostgreSQL development connection:

- Username: the `POSTGRES_USER` value in `.env` (default: `myuser`)
- Database: the `POSTGRES_DB` value in `.env` (default: `mydatabase`)
- Password: the `POSTGRES_PASSWORD` value in `.env`

Analytics development credentials:

- PostgreSQL username: `ANALYTICS_POSTGRES_USER` (default: `analytics_user`)
- PostgreSQL database: `ANALYTICS_POSTGRES_DB` (default: `erasmusic_analytics`)
- PostgreSQL password: `ANALYTICS_POSTGRES_PASSWORD`
- Grafana username: `GRAFANA_ADMIN_USER` (default: `admin`)
- Grafana password: `GRAFANA_ADMIN_PASSWORD`

## Development workflow

The `app/`, analytics packages, Grafana configuration, and `tests/` directories
are mounted into the API container, and Uvicorn runs with reload enabled.
Python source and test changes are available without rebuilding the API image.
The dedicated analytics consumer, producer, and load-control images must be
rebuilt after changing their source or requirements.

Rebuild the API after changing its `Dockerfile` or `requirements.txt`:

```bash
docker compose up --build
```

Rebuild only the analytics consumer after changing its source, Dockerfile, or
requirements:

```bash
docker compose --profile analytics up -d --build analytics-consumer
```

This uses the default of eight consumers. Add `--scale analytics-consumer=1`
to keep a single consumer after rebuilding.

The producer image is rebuilt automatically by adding `--build` to its one-shot
command:

```bash
docker compose --profile analytics --profile producer \
  run --rm --build analytics-producer
```

Rebuild and restart only the Load Lab after changing `load_control/`, the
producer runtime it shares, its Dockerfile, or its requirements:

```bash
docker compose --profile analytics up -d --build load-control
```

## Running tests

When the API container is running:

```bash
docker compose exec api python -m unittest discover -v
```

Without an existing API container:

```bash
docker compose run --rm api python -m unittest discover -v
```

### Reset and reseed

The following command permanently deletes this Compose project's local
PostgreSQL, Neo4j, Kafka, and Grafana data:

```bash
docker compose --profile analytics --profile seed down -v --remove-orphans
```

Then choose which stack to restart.

**Seed the application databases:**

```bash
docker compose --profile seed up -d --build
```

**Seed the application databases and start analytics:**

```bash
docker compose --profile analytics --profile seed up -d --build
```

For either mode, follow `docker compose logs -f postgres-seed neo4j-seed`
until both seed jobs finish. The analytics database starts empty; use the Load
Lab or CLI producer to send events.

Use the same reset procedure after changing PostgreSQL initialization scripts
or when a seed import fails partway through. Both `scripts/psql-init/` and
`scripts/analytics-psql-init/` run only when their respective PostgreSQL volume
is first created. The idempotent files in `scripts/analytics-migrations/` are
also applied by `analytics-migrate` whenever the analytics profile starts, so
the load-test history schema is added to existing analytics volumes without a
reset. Other initialization schema changes still require an explicit migration
or a volume reset.

## Troubleshooting

### A password change is ignored

Database credentials are initialized when volumes are created. Changing `.env`
does not update credentials in existing volumes. Reset the volumes and start the
stack again.
