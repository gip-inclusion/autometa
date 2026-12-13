# Benchmarks

Performance benchmarks for card retrieval and other tasks.

## Card Retrieval

Tests how well the markdown and SQLite card stores perform at finding relevant Metabase cards.

```bash
python benchmarks/card_retrieval.py
```

Results saved to `card_retrieval_results.json`.

## Turn stress test

Drives a served application with the fake agent (`AGENT_BACKEND=fake`) through bursts, queued messages, Stop,
duplicate sends, several writers, a deploy, a killed worker, a Redis that loses its keys and a Postgres outage, then counts broken promises
from each conversation's final state: a conversation left running, a message lost, answered twice or by the
wrong answer, a queued text neither sent nor returned. It also reports send-to-first-event and send-to-end
latency, and how long the system takes to settle after each fault.

It starts and stops the server itself (one run per worker count), creates its own database, and restarts or
pauses the Postgres and Redis containers it is given: point it at throwaway containers only.

```bash
docker run -d --name autometa-runner-db -p 127.0.0.1:5571:5432 -e POSTGRES_USER=autometa \
  -e POSTGRES_PASSWORD=autometa -e POSTGRES_DB=autometa pgvector/pgvector:pg16
docker run -d --name autometa-runner-redis -p 127.0.0.1:6381:6379 redis:7-alpine redis-server --save '' --appendonly no
docker run -d --name autometa-runner-s3 -p 127.0.0.1:9041:9000 -e RUSTFS_ACCESS_KEY=autometa \
  -e RUSTFS_SECRET_KEY=autometa -e RUSTFS_SERVER_DOMAINS=localhost rustfs/rustfs:1.0.0   # then create bucket `autometa`

uv run python benchmarks/turn_stress.py --repo . --label branch --out /tmp/turn-stress/branch.json
uv run python benchmarks/turn_stress.py --repo ../other-checkout --label main --out /tmp/turn-stress/main.json
```

`--repo` is the checkout whose code is served, so two versions run under the same harness. `--workers 1,3`
(default) runs every scenario with one then three server processes; `--scenarios` picks some; `--cap` is how long
a conversation may stay running before it counts as stuck (120 s). Redis runs without persistence so that
killing it loses its keys; `writers` only applies to code where several people can write in a conversation.

The multi-writer scenarios (`writers_at_once`, `writers_idle_page`, `writer_removed`, `stop_by_other`,
`kill_worker_mid_chain`, `deploy_mid_chain`) put two or three other writers in each conversation. The final state is
read as each writer, since each person only sees their own waiting and returned messages, and the judge also counts a
turn run under another name, a removed member's message that ran, a text returned to someone else, and one
person's messages out of order.
