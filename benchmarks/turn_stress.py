"""Épreuve des tours en conditions réelles : une application servie, l'agent factice, des pannes, et le compte des promesses rompues."""

import argparse
import asyncio
import json
import logging
import os
import signal
import statistics
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import redis.asyncio as aioredis
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

logger = logging.getLogger(__name__)

ANSWER = "Réponse factice : "
SLOTS_PER_WORKER = 4


@dataclass
class Sent:
    token: str
    accepted: str
    expect: str
    at: float
    user: str | None = None


@dataclass
class Talk:
    """Une conversation de l'épreuve : qui l'écrit, ce qui y a été envoyé, ce qu'on en attend."""

    id: str
    user: str
    sent: list[Sent] = field(default_factory=list)


class Bench:
    def __init__(self, args, workers: int):
        self.args, self.workers = args, workers
        self.slots = workers * SLOTS_PER_WORKER
        self.base = f"http://127.0.0.1:{args.port}"
        self.database = f"stress_{args.label}_{workers}w".replace("-", "_")
        self.database_url = f"{args.postgres}/{self.database}"
        self.http = httpx.AsyncClient(base_url=self.base, timeout=20)
        self.server: subprocess.Popen | None = None
        self.log = Path(args.out).with_suffix(f".{workers}w.log")
        self.first_update: dict[str, float] = {}
        self.done: dict[str, list[float]] = {}
        self.listener: asyncio.Task | None = None
        self.talks = 0

    def env(self) -> dict:
        return {
            **os.environ,  # noqa: TID251
            "DATABASE_URL": self.database_url,
            "REDIS_URL": self.args.redis,
            "AGENT_BACKEND": "fake",
            "AGENT_FALLBACK_BACKEND": "",
            "AUTOMETA_ENV": "",
            "WEB_WORKERS": str(self.workers),
            "MAX_CONCURRENT_AGENTS": str(SLOTS_PER_WORKER),
            "MEMORY_PROFILE_INTERVAL": "0",
            "WEB_DEBUG": "false",
            "S3_ENDPOINT": self.args.s3,
            "S3_BUCKET": "autometa",
            "S3_ACCESS_KEY": "autometa",
            "S3_SECRET_KEY": "autometa",
            "SLACK_BOT_TOKEN": "",
            "SLACK_CHAT_APP_TOKEN": "",
            "SENTRY_DSN": "",
            "ADMIN_USERS": "admin@localhost",
        }

    def psql(self, sql: str) -> None:
        subprocess.run(
            ["docker", "exec", self.args.postgres_container, "psql", "-U", "autometa", "-d", "postgres", "-c", sql],
            check=True,
            capture_output=True,
        )

    def prepare_database(self) -> None:
        self.psql(f"DROP DATABASE IF EXISTS {self.database} WITH (FORCE)")
        self.psql(f"CREATE DATABASE {self.database}")
        subprocess.run(
            [self.args.python, "-m", "alembic", "upgrade", "head"],
            cwd=self.args.repo,
            env=self.env(),
            check=True,
            capture_output=True,
        )

    async def start_server(self) -> None:
        command = [self.args.python, "-m", "uvicorn", "web.app:app", "--host", "127.0.0.1"]
        command += ["--port", str(self.args.port), "--workers", str(self.workers)]
        with self.log.open("a") as log:
            self.server = subprocess.Popen(command, cwd=self.args.repo, env=self.env(), stdout=log, stderr=log)
        for _ in range(120):
            try:
                if (await self.http.get("/api/auth/status")).json().get("backend") == "fake":
                    await asyncio.sleep(2)
                    return
            except (httpx.HTTPError, ValueError) as error:
                logger.debug("application pas encore prête : %s", error)
            await asyncio.sleep(0.5)
        raise RuntimeError("l'application ne répond pas")

    def worker_pids(self) -> list[int]:
        listed = subprocess.run(
            ["pgrep", "-P", str(self.server.pid), "-fl", "spawn_main"], capture_output=True, text=True
        )
        return [int(line.split()[0]) for line in listed.stdout.splitlines() if "resource_tracker" not in line]

    def stop_server(self, hard: bool = False) -> None:
        if not self.server:
            return
        children = self.worker_pids()
        self.server.send_signal(signal.SIGKILL if hard else signal.SIGTERM)
        try:
            self.server.wait(timeout=20)
        except subprocess.TimeoutExpired:
            self.server.kill()
        for pid in children:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                logger.debug("processus %s déjà arrêté", pid)
        self.server = None

    async def listen(self) -> None:
        """Note, par conversation, le premier signal de réponse et les fins de tour que le serveur publie."""
        while True:
            try:
                pubsub = aioredis.from_url(self.args.redis, decode_responses=True).pubsub()
                await pubsub.psubscribe("autometa:conv:*")
                async for heard in pubsub.listen():
                    if heard["type"] != "pmessage":
                        continue
                    conv_id = heard["channel"].rsplit(":", 1)[1]
                    if heard["data"] == "update":
                        self.first_update.setdefault(conv_id, time.monotonic())
                    elif heard["data"].startswith("done:"):
                        self.done.setdefault(conv_id, []).append(time.monotonic())
            except (aioredis.RedisError, OSError) as error:
                logger.debug("écoute de Redis perdue, reprise : %s", error)
                await asyncio.sleep(0.5)

    async def open(self) -> Talk:
        self.talks += 1
        user = f"stress-{self.talks}@example.org"
        created = await self.http.post("/api/conversations", headers={"X-Forwarded-Email": user})
        return Talk(created.json()["id"], user)

    async def post(
        self, talk: Talk, slow: int, expect: str, queue: bool = False, record: bool = True, writer: str | None = None
    ) -> str:
        """Envoie un message au jeton unique ; rend comment le serveur l'a pris : started, queued, ou son refus."""
        token = f"jeton-{uuid.uuid4().hex[:10]}"
        # Why: écrit par `writer`, une autre personne que la propriétaire, le message demande au moteur de dire
        # au nom de qui le tour lui arrive ; le jeton reste le dernier mot, c'est par lui qu'on retrouve la réponse.
        body = {"content": f"[slow:{slow}] {'[who] ' if writer else ''}{token}", "queue": queue}
        at = time.monotonic()
        try:
            answer = await self.http.post(
                f"/api/conversations/{talk.id}/messages", json=body, headers={"X-Forwarded-Email": writer or talk.user}
            )
            accepted = answer.json().get("status") if answer.status_code == 200 else f"http {answer.status_code}"
        except (httpx.HTTPError, ValueError) as error:
            accepted = f"erreur {type(error).__name__}"
        if record or accepted in ("started", "queued"):
            talk.sent.append(Sent(token, accepted, expect, at, writer))
        return accepted

    async def stop(self, talk: Talk) -> None:
        await self.http.post(f"/api/conversations/{talk.id}/cancel", headers={"X-Forwarded-Email": talk.user})

    async def read(self, talk: Talk) -> dict:
        got = await self.http.get(f"/api/conversations/{talk.id}", headers={"X-Forwarded-Email": talk.user})
        return got.json()

    def running(self) -> int | None:
        """Le nombre de conversations que la base dit en cours ; None si elle ne répond pas."""
        try:
            engine = create_engine(self.database_url, pool_pre_ping=True, connect_args={"connect_timeout": 2})
            with engine.connect() as connection:
                return connection.execute(text("SELECT count(*) FROM conversations WHERE needs_response = 1")).scalar()
        except SQLAlchemyError:
            return None

    async def settled(self, cap: float) -> float | None:
        """Attend qu'aucune conversation ne soit en cours ; rend les secondes passées, None au-delà de `cap`."""
        began = time.monotonic()
        while time.monotonic() - began < cap:
            if await asyncio.to_thread(self.running) == 0:
                return round(time.monotonic() - began, 1)
            await asyncio.sleep(0.5)
        return None

    async def users_of(self, talk: Talk) -> int:
        return sum(1 for m in (await self.read(talk))["messages"] if m["type"] == "user")


async def idle(bench: Bench) -> list[Talk]:
    """Un tour à la fois sur un serveur au repos : ce que coûte le chemin d'un envoi jusqu'au moteur."""
    talks = [await bench.open() for _ in range(20)]
    for talk in talks:
        await bench.post(talk, 0, "answered")
        await asyncio.sleep(0.4)
    return talks


async def burst(bench: Bench) -> list[Talk]:
    """Dix fois plus de conversations que de créneaux, chacune un tour court."""
    talks = [await bench.open() for _ in range(10 * SLOTS_PER_WORKER)]
    await asyncio.gather(*(bench.post(talk, 1, "answered") for talk in talks))
    return talks


async def queue(bench: Bench) -> list[Talk]:
    """Deux messages mis en attente pendant un tour, un troisième pendant le tour enchaîné."""

    async def play(talk: Talk) -> None:
        await bench.post(talk, 2, "answered")
        await asyncio.sleep(0.3)
        await bench.post(talk, 0, "sent", queue=True)
        await bench.post(talk, 3, "answered", queue=True)
        for _ in range(60):
            if await bench.users_of(talk) >= 3:
                break
            await asyncio.sleep(0.25)
        await bench.post(talk, 0, "answered", queue=True)

    talks = [await bench.open() for _ in range(bench.slots)]
    await asyncio.gather(*(play(talk) for talk in talks))
    return talks


async def stop(bench: Bench) -> list[Talk]:
    """Arrêter un tour qui a un message en attente, puis renvoyer aussitôt."""

    async def play(talk: Talk) -> None:
        await bench.post(talk, 6, "interrupted")
        await bench.post(talk, 0, "returned", queue=True)
        await asyncio.sleep(1.5)
        await bench.stop(talk)
        await bench.post(talk, 1, "answered")

    talks = [await bench.open() for _ in range(bench.slots)]
    await asyncio.gather(*(play(talk) for talk in talks))
    return talks


async def stop_chained(bench: Bench) -> list[Talk]:
    """Arrêter le tour enchaîné par la file, puis renvoyer aussitôt."""

    async def play(talk: Talk) -> None:
        await bench.post(talk, 1, "answered")
        await bench.post(talk, 6, "interrupted", queue=True)
        for _ in range(60):
            if await bench.users_of(talk) >= 2:
                break
            await asyncio.sleep(0.25)
        await asyncio.sleep(1)
        await bench.stop(talk)
        await bench.post(talk, 1, "answered")

    talks = [await bench.open() for _ in range(bench.slots)]
    await asyncio.gather(*(play(talk) for talk in talks))
    return talks


async def stop_waiting(bench: Bench) -> list[Talk]:
    """Arrêter un tour qui attend encore son créneau, puis renvoyer aussitôt."""
    busy = [await bench.open() for _ in range(bench.slots)]
    await asyncio.gather(*(bench.post(talk, 5, "answered") for talk in busy))
    await asyncio.sleep(0.5)
    late = [await bench.open() for _ in range(SLOTS_PER_WORKER)]

    async def play(talk: Talk) -> None:
        await bench.post(talk, 2, "interrupted")
        await asyncio.sleep(1)
        await bench.stop(talk)
        await bench.post(talk, 1, "answered")

    await asyncio.gather(*(play(talk) for talk in late))
    return [*busy, *late]


async def duplicates(bench: Bench) -> list[Talk]:
    """Cinq envois simultanés du même geste : un seul tour, sans puis avec mise en attente."""

    async def play(talk: Talk, queued: bool) -> None:
        expect = "sent" if queued else "answered"
        taken = await asyncio.gather(*(bench.post(talk, 1, expect, queue=queued, record=False) for _ in range(5)))
        talk.sent.sort(key=lambda sent: sent.at)
        if taken.count("started") != 1:
            talk.sent.append(Sent(f"{taken.count('started')} tours ouverts", "started", "one-turn", time.monotonic()))

    talks = [await bench.open() for _ in range(2 * SLOTS_PER_WORKER)]
    await asyncio.gather(*(play(talk, index % 2 == 1) for index, talk in enumerate(talks)))
    return talks


async def writers(bench: Bench) -> list[Talk]:
    """Trois personnes écrivent pendant le tour d'une quatrième : chaque tour enchaîné se joue au nom de son auteur."""
    talks = [await bench.open() for _ in range(bench.slots)]
    opened = await asyncio.gather(
        *(
            bench.http.put(
                f"/api/conversations/{talk.id}/access",
                json={"access": "open"},
                headers={"X-Forwarded-Email": talk.user},
            )
            for talk in talks
        )
    )
    if any(answer.status_code != 200 for answer in opened):
        return []

    async def play(talk: Talk) -> None:
        await bench.post(talk, 2, "answered")
        for index in (1, 2, 1, 3):
            await bench.post(talk, 1, "answered", queue=True, writer=f"writer-{index}-{talk.user}")

    await asyncio.gather(*(play(talk) for talk in talks))
    return talks


async def loaded(bench: Bench, slow: int) -> list[Talk]:
    """Deux fois plus de tours longs que de créneaux : la moitié tourne, l'autre attend dans la file."""
    talks = [await bench.open() for _ in range(2 * bench.slots)]
    await asyncio.gather(*(bench.post(talk, slow, "any") for talk in talks))
    await asyncio.sleep(2)
    return talks


async def kill_worker(bench: Bench) -> list[Talk]:
    """Tuer un processus du serveur en plein tour ; seul, il est relancé comme le ferait l'hébergeur."""
    talks = await loaded(bench, 8)
    if bench.workers == 1:
        bench.stop_server(hard=True)
        await asyncio.sleep(3)
        await bench.start_server()
    else:
        os.kill(bench.worker_pids()[0], signal.SIGKILL)
    return talks


async def deploy(bench: Bench) -> list[Talk]:
    """Arrêter proprement le serveur en plein tour et le relancer, comme à chaque déploiement."""
    talks = await loaded(bench, 8)
    await asyncio.to_thread(bench.stop_server)
    await bench.start_server()
    return talks


async def redis_restart(bench: Bench) -> list[Talk]:
    """Tuer Redis en plein tour et le relancer : sans arrêt propre il ne sauve rien, ses clés et sa file sont perdues."""
    talks = await loaded(bench, 8)
    await asyncio.to_thread(subprocess.run, ["docker", "kill", bench.args.redis_container], capture_output=True)
    await asyncio.sleep(3)
    await asyncio.to_thread(subprocess.run, ["docker", "start", bench.args.redis_container], capture_output=True)
    return talks


async def postgres_restart(bench: Bench) -> list[Talk]:
    """Arrêter Postgres cinq secondes en plein tour."""
    talks = await loaded(bench, 8)
    await asyncio.to_thread(subprocess.run, ["docker", "stop", bench.args.postgres_container], capture_output=True)
    await asyncio.sleep(5)
    await asyncio.to_thread(subprocess.run, ["docker", "start", bench.args.postgres_container], capture_output=True)
    return talks


async def postgres_pause(bench: Bench) -> list[Talk]:
    """Geler Postgres huit secondes en plein tour : les connexions restent ouvertes et muettes."""
    talks = await loaded(bench, 8)
    await asyncio.to_thread(subprocess.run, ["docker", "pause", bench.args.postgres_container], capture_output=True)
    await asyncio.sleep(8)
    await asyncio.to_thread(subprocess.run, ["docker", "unpause", bench.args.postgres_container], capture_output=True)
    return talks


SCENARIOS = {
    "idle": idle,
    "burst": burst,
    "queue": queue,
    "stop": stop,
    "stop_chained": stop_chained,
    "stop_waiting": stop_waiting,
    "duplicates": duplicates,
    "writers": writers,
    "deploy": deploy,
    "kill_worker": kill_worker,
    "redis_restart": redis_restart,
    "postgres_restart": postgres_restart,
    "postgres_pause": postgres_pause,
}
FAULTS = {"deploy", "kill_worker", "redis_restart", "postgres_restart", "postgres_pause"}


def segments(messages: list[dict]) -> list[tuple[list[str], list[dict]]]:
    """Le fil découpé en tours : les questions parties ensemble, puis ce qui les suit jusqu'aux questions suivantes."""
    found: list[tuple[list[str], list[dict]]] = []
    for message in messages:
        if message["type"] == "user":
            if not found or found[-1][1]:
                found.append(([], []))
            found[-1][0].append(message["content"])
        elif found:
            found[-1][1].append(message)
    return found


def judge(talk: Talk, state: dict) -> list[str]:
    """Les promesses rompues dans une conversation, d'après son état final."""
    broken = []
    if state["is_running"]:
        broken.append("stuck_running")
    turns = segments(state["messages"])
    questions = [content for asked, _ in turns for content in asked]
    waiting = [entry["content"] for entry in state["queue"]]
    returned = [entry["content"] for entry in state["returned"]]
    answers = [m["content"] for _, after in turns for m in after if m["type"] == "assistant" and ANSWER in m["content"]]
    if waiting and not state["is_running"]:
        broken.append("queue_limbo")
    for asked, after in turns:
        replies = [m["content"] for m in after if m["type"] == "assistant" and ANSWER in m["content"]]
        if not [m for m in after if m["type"] in ("assistant", "limit")] and not state["is_running"]:
            broken.append("unanswered")
        if len(replies) > 1:
            broken.append("answered_twice")
        if any(asked[-1].split()[-1] not in reply for reply in replies):
            broken.append("wrong_answer")
    for sent in talk.sent:
        if sent.expect == "one-turn":
            broken.append("turn_opened_twice")
            continue
        if sent.accepted not in ("started", "queued"):
            if sent.expect != "any":
                broken.append("refused")
            continue
        asked = sum(sent.token in content for content in questions)
        kept = sum(sent.token in content for content in [*waiting, *returned])
        answered = sum(sent.token in content for content in answers)
        if asked + kept == 0:
            broken.append("lost_message")
        if asked + kept > 1:
            broken.append("duplicated_message")
        if answered > 1:
            broken.append("answered_twice")
        if sent.user and any(
            sent.token in content and f"(au nom de {sent.user})" not in content for content in answers
        ):
            broken.append("wrong_identity")
        if sent.expect == "answered" and answered == 0:
            broken.append("not_answered")
        if sent.expect == "interrupted" and answered:
            broken.append("answered_after_stop")
        if sent.expect == "sent" and not asked:
            broken.append("queued_not_sent")
        if sent.expect == "returned" and not kept:
            broken.append("queued_not_returned")
    return broken


def fate(sent: Sent, state: dict) -> str:
    """Ce qu'est devenu un message accepté : answered, interrupted, returned, waiting, unanswered ou lost."""
    for asked, after in segments(state["messages"]):
        if any(sent.token in content for content in asked):
            if any(m["type"] == "assistant" and ANSWER in m["content"] for m in after):
                return "answered"
            return "interrupted" if any(m["type"] in ("assistant", "limit") for m in after) else "unanswered"
    for kept in ("returned", "queue"):
        if any(sent.token in entry["content"] for entry in state[kept]):
            return "waiting" if kept == "queue" else kept
    return "lost"


def spread(values: list[float]) -> dict | None:
    if not values:
        return None
    ordered = sorted(values)
    return {
        "n": len(ordered),
        "p50": round(statistics.median(ordered), 2),
        "p95": round(ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))], 2),
        "max": round(ordered[-1], 2),
    }


async def healthy(bench: Bench) -> float | None:
    """Un tour neuf après l'épreuve : les secondes jusqu'à sa réponse, None s'il n'en vient pas en 60 s."""
    try:
        talk = await bench.open()
        began = time.monotonic()
        if await bench.post(talk, 0, "answered") != "started":
            return None
        while time.monotonic() - began < 60:
            state = await bench.read(talk)
            if not state["is_running"] and any(ANSWER in m["content"] for m in state["messages"]):
                return round(time.monotonic() - began, 1)
            await asyncio.sleep(0.5)
    except (httpx.HTTPError, ValueError, KeyError) as error:
        logger.debug("tour de contrôle sans réponse : %s", error)
    return None


async def run_scenario(bench: Bench, name: str) -> dict:
    bench.first_update.clear()
    bench.done.clear()
    began = time.monotonic()
    talks = await SCENARIOS[name](bench)
    fault_at = time.monotonic()
    recovery = await bench.settled(bench.args.cap)
    probe = await healthy(bench)
    counts: dict[str, int] = {}
    examples: dict[str, str] = {}
    fates: dict[str, int] = {}
    for talk in talks:
        try:
            state = await bench.read(talk)
            broken = judge(talk, state)
            for sent in talk.sent:
                if sent.expect == "one-turn":
                    continue
                became = fate(sent, state) if sent.accepted in ("started", "queued") else "refused"
                fates[became] = fates.get(became, 0) + 1
        except (httpx.HTTPError, ValueError, KeyError) as error:
            broken = [f"unreadable {type(error).__name__}"]
        for kind in broken:
            counts[kind] = counts.get(kind, 0) + 1
            examples.setdefault(kind, talk.id)
    first, ended = [], []
    for talk in talks:
        direct = [sent for sent in talk.sent if sent.accepted == "started"]
        if len(talk.sent) == 1 and direct:
            if talk.id in bench.first_update:
                first.append(bench.first_update[talk.id] - direct[0].at)
            if bench.done.get(talk.id):
                ended.append(bench.done[talk.id][0] - direct[0].at)
    result = {
        "scenario": name,
        "workers": bench.workers,
        "conversations": len(talks),
        "messages": sum(len(talk.sent) for talk in talks),
        "violations": counts,
        "fates": fates,
        "examples": examples,
        "settled_after_s": recovery if recovery is not None else f"> {bench.args.cap}",
        "probe_answered_after_s": probe if probe is not None else "no answer in 60 s",
        "duration_s": round(time.monotonic() - began, 1),
    }
    if name in FAULTS:
        result["note"] = f"panne à +{round(fault_at - began, 1)} s ; settled_after_s compte depuis la panne"
    else:
        result["send_to_first_event_s"] = spread(first)
        result["send_to_end_s"] = spread(ended)
    return result


async def run(args) -> list[dict]:
    results = []
    for workers in [int(count) for count in args.workers.split(",")]:
        bench = Bench(args, workers)
        bench.log.unlink(missing_ok=True)
        await asyncio.to_thread(bench.prepare_database)
        bench.listener = asyncio.create_task(bench.listen())
        for name in args.scenarios.split(","):
            await (aioredis.from_url(args.redis)).flushdb()
            await bench.start_server()
            try:
                result = await run_scenario(bench, name)
            finally:
                bench.stop_server()
            results.append(result)
            print(json.dumps(result, ensure_ascii=False), flush=True)
            Path(args.out).write_text(json.dumps({"label": args.label, "results": results}, indent=2))
        bench.listener.cancel()
        await bench.http.aclose()
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".", help="le code à servir")
    parser.add_argument("--label", required=True, help="le nom de cette version dans les résultats")
    parser.add_argument("--out", required=True, help="le fichier JSON des résultats")
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--port", type=int, default=8841)
    parser.add_argument("--workers", default="1,3", help="nombres de processus du serveur à éprouver")
    parser.add_argument("--scenarios", default=",".join(SCENARIOS))
    parser.add_argument("--cap", type=float, default=120, help="secondes d'attente avant de dire un tour bloqué")
    parser.add_argument("--postgres", default="postgresql://autometa:autometa@127.0.0.1:5571")
    parser.add_argument("--postgres-container", default="autometa-runner-db")
    parser.add_argument("--redis", default="redis://127.0.0.1:6381/3")
    parser.add_argument("--redis-container", default="autometa-runner-redis")
    parser.add_argument("--s3", default="http://127.0.0.1:9041")
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
