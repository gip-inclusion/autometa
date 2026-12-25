"""Faux Slack et faux magasin des tests de « Demander à Autometa » : assez fidèles pour jouer un fil entier."""

import json
from dataclasses import replace
from itertools import count, takewhile

from slack_sdk.errors import SlackApiError

from tests.module_copy import module_copy
from web import access, config, slack_ask, slack_context, slack_people
from web.stores.records import Conversation, Message
from web.stores.turns import CLEAN, Closed, Turn

BASE = "https://autometa.example"
BOT = "U0BOT"
CHANNEL = "C0TEST"
OWNER = "camille.martin@inclusion.gouv.fr"
PEOPLE = {
    "U1": {"real_name": "Camille Martin", "profile": {"email": "Camille.Martin@inclusion.gouv.fr", "display_name": ""}},
    "U2": {"real_name": "Louis", "profile": {"email": "louis@inclusion.gouv.fr", "display_name": "Louis D."}},
    "U3": {"real_name": "Invitée", "is_restricted": True, "profile": {"email": "x@inclusion.gouv.fr"}},
    "U4": {"real_name": "Externe", "is_stranger": True, "profile": {}},
    "U5": {"real_name": "Noa", "profile": {"email": "noa@inclusion.gouv.fr", "display_name": "Noa"}},
    "U6": {"real_name": "Admin", "profile": {"email": "admin@inclusion.gouv.fr", "display_name": "Admin"}},
    "U7": {"real_name": "Voisine", "team_id": "T0OTHER", "profile": {"email": "voisine@inclusion.gouv.fr"}},
    "U8": {"real_name": "Partie", "deleted": True, "profile": {"email": "partie@inclusion.gouv.fr"}},
    "U10": {"real_name": "Partenaire", "profile": {"email": "x@partenaire.example", "display_name": "Partenaire"}},
    BOT: {"real_name": "Autometa", "is_bot": True, "profile": {}},
}


def refused(mocker, error="not_in_channel", retry_after=None):
    response = mocker.MagicMock(get={"error": error}.get)
    response.headers = {"Retry-After": retry_after} if retry_after else {}
    return SlackApiError("refused", response)


def reply(user, text, ts, **more):
    return {"user": user, "text": text, "ts": ts, **more}


def slack(mocker, replies=(), info=None):
    """Un Slack qui connaît quelques personnes, un fil, un canal public, et poste des messages numérotés."""
    web = mocker.MagicMock()

    def users_info(user):
        if user not in PEOPLE:
            raise refused(mocker, "user_not_found")
        return {"user": {"team_id": "T0HOME"} | PEOPLE[user]}

    posted = iter(range(1, 100))
    web.users_info.side_effect = users_info
    web.conversations_replies.return_value = {"messages": list(replies)}
    web.conversations_info.return_value = {"channel": info or {"is_channel": True, "is_private": False}}
    web.conversations_members.return_value = {"members": []}
    web.chat_postMessage.side_effect = lambda **given: {
        "channel": given["channel"],
        "ts": f"17000009{next(posted):02d}.0",
    }
    return web


class Store:
    """Le magasin en mémoire : une conversation par fil, ses messages, sa file, son tour, comme le vrai."""

    def __init__(self):
        self.convs, self.messages, self.ids = {}, {}, iter(range(1, 1000))
        self.opening, self.turns, self.turn_ids, self.outcomes = {}, [], count(1), {}

    def slack_conversation(self, channel, thread_ts):
        found = [c.id for c in self.convs.values() if (c.slack_channel, c.slack_thread_ts) == (channel, thread_ts)]
        return found[0] if found else None

    def slack_thread_conversation(self, channel, thread_ts, user_id, private=False):
        existing = self.slack_conversation(channel, thread_ts)
        if existing:
            return existing, False
        conv_id = f"conv{len(self.convs) + 1:04d}"
        self.convs[conv_id] = Conversation(
            id=conv_id,
            user_id=user_id,
            origin="slack",
            slack_channel=channel,
            slack_thread_ts=thread_ts,
            access=access.RESTRICTED if private else access.OPEN,
        )
        self.messages[conv_id] = []
        return conv_id, True

    def invite_at_creation(self, conv_id, emails, added_by):
        conv = self.convs[conv_id]
        self.update_conversation(
            conv_id, members=[*conv.members, *(e for e in emails if not access.is_member(conv, e))]
        )

    def get_conversation(self, conv_id, include_messages=True):
        return self.convs.get(conv_id)

    def update_conversation(self, conv_id, **fields):
        self.convs[conv_id] = replace(self.convs[conv_id], **fields)

    def delete_conversation(self, conv_id):
        self.convs.pop(conv_id, None)

    def add_message(self, conv_id, kind, content):
        self.messages[conv_id].append((next(self.ids), kind, content))
        return self.messages[conv_id][-1][0]

    def author_of(self, conv_id, entry=None):
        conv = self.convs[conv_id]
        return ((entry.get("author") if entry else conv.turn_user) or conv.user_id or "").lower()

    def shut_out(self, conv_id, author):
        conv = self.convs[conv_id]
        return not access.can_write(conv, author or conv.user_id)

    def take_back(self, conv_id, author, from_slack):
        conv = self.convs[conv_id]
        owner = access.is_owner(conv, author or conv.user_id)
        if conv.origin == "slack" and not from_slack and not conv.slack_locked and owner:
            self.update_conversation(conv_id, slack_locked=True, access=access.SHARED)

    def start_turn(self, conv_id, content, author=None, from_slack=False):
        conv = self.convs[conv_id]
        if conv.needs_response or self.shut_out(conv_id, author):
            return None
        self.take_back(conv_id, author, from_slack)
        self.update_conversation(conv_id, needs_response=True, turn_user=author)
        question = Message(id=self.add_message(conv_id, "user", content), conversation_id=conv_id, content=content)
        self.opening[conv_id] = (question.id, author or conv.user_id)
        return question

    def submit_turn(self, conv_id, question_id, prompt, trace_headers=None):
        question, user = self.opening.get(conv_id, (None, None))
        if question != question_id:
            return False
        del self.opening[conv_id]
        self.turns.append(Turn(next(self.turn_ids), conv_id, question_id, prompt, user))
        return True

    def depart(self, conv_id, group):
        """Le tour, prêt à jouer, des messages en attente qui partent."""
        sent, asked, from_slack = self.leave(conv_id, group)
        user = group[0].get("author") or self.convs[conv_id].user_id
        self.turns.append(Turn(next(self.turn_ids), conv_id, sent[-1], asked, user, from_slack))
        return self.turns[-1]

    def queue_message(self, conv_id, content, author=None, **slack):
        conv = self.convs[conv_id]
        if not conv.needs_response or self.shut_out(conv_id, author):
            return None
        self.take_back(conv_id, author, bool(slack))
        mention = {"author": author, **slack} if author else slack
        entry = {"id": f"e{next(self.ids)}", "content": content, "status": "waiting", **mention}
        self.update_conversation(conv_id, pending_messages=[*conv.pending_messages, entry])
        return [e for e in self.convs[conv_id].pending_messages if not e.get("slack")]

    def head_run(self, conv_id):
        pending = self.convs[conv_id].pending_messages
        waiting = [e for e in pending if e["status"] == "waiting" and not self.shut_out(conv_id, e.get("author"))]
        return list(takewhile(lambda e: self.author_of(conv_id, e) == self.author_of(conv_id, waiting[0]), waiting))

    def next_turn(self, conv_id):
        group = self.head_run(conv_id)
        if not group or self.convs[conv_id].needs_response:
            return None
        self.update_conversation(conv_id, needs_response=True, turn_user=group[0].get("author"))
        return self.depart(conv_id, group)

    def leave(self, conv_id, group):
        kept = [e for e in self.convs[conv_id].pending_messages if e not in group]
        self.update_conversation(conv_id, pending_messages=kept)
        sent = [self.add_message(conv_id, "user", entry["content"]) for entry in group]
        threads = [e["slack"] for e in group if e.get("slack")]
        if not threads:
            return sent, group[-1]["content"], False
        self.add_message(conv_id, "slack_context", slack_context.merged(threads))
        return sent, slack_context.prompt(slack_context.merged(threads), group[-1]["content"]), True

    def close_turn(self, conv_id, outcome, turn_id=None, note=None, question_id=None):
        conv = self.convs[conv_id]
        if not conv.needs_response or (question_id is not None and question_id != self.last_user_message_id(conv_id)):
            return None
        self.opening.pop(conv_id, None)
        # Why: par la classe — un test qui remplace la lecture de la dernière question compte ses appels.
        self.outcomes[conv_id, Store.last_user_message_id(self, conv_id)] = outcome
        group = self.head_run(conv_id) if outcome == CLEAN else []
        if group:
            self.update_conversation(conv_id, turn_user=group[0].get("author"))
            return Closed(None, self.depart(conv_id, group))
        if not group:
            returned = [{**e, "status": "returned"} for e in conv.pending_messages]
            self.update_conversation(conv_id, pending_messages=returned)
        self.update_conversation(conv_id, needs_response=False)
        if note:
            self.add_message(conv_id, "assistant", note)
        return Closed(None)

    def outcome_of(self, conv_id, question_id):
        return self.outcomes.get((conv_id, question_id))

    def turned_away(self, conv_id):
        conv = self.convs[conv_id]
        others = [e for e in conv.pending_messages if e.get("slack") and self.shut_out(conv_id, e.get("author"))]
        self.update_conversation(conv_id, pending_messages=[e for e in conv.pending_messages if e not in others])
        return others

    def pending_messages(self, conv_id):
        return self.convs[conv_id].pending_messages

    def take_queued(self, conv_id, entry_id, reader=None):
        kept = [e for e in self.convs[conv_id].pending_messages if e["id"] != entry_id]
        self.update_conversation(conv_id, pending_messages=kept)

    def slack_contexts(self, conv_id, since=0):
        return [
            content for n, kind, content in self.messages.get(conv_id, []) if kind == "slack_context" and n >= since
        ]

    def clear_slack_message(self, conv_id, message_ts):
        if conv_id in self.convs and self.convs[conv_id].slack_message_ts == message_ts:
            self.update_conversation(conv_id, slack_message_ts=None, slack_question_id=None)
            return True
        return False

    def last_user_message_id(self, conv_id):
        return max((n for n, kind, _ in self.messages.get(conv_id, []) if kind == "user"), default=0)

    def get_thread_messages(self, conv_id, since=0):
        return [m for m in self.messages.get(conv_id, []) if m[0] >= since]

    def slack_live_conversations(self):
        return [
            c.id
            for c in self.convs.values()
            if c.slack_message_ts or [e for e in c.pending_messages if e["status"] == "waiting"]
        ]

    def thread(self, conv_id):
        """Le dernier fil gardé par la conversation, lu."""
        return json.loads(self.slack_contexts(conv_id)[-1])


class Signals:
    """Le signal de la conversation tel que le flux de la page le reçoit : une suite de messages, puis le silence."""

    def __init__(self, *heard):
        self.heard, self.closed = list(heard), False

    async def get_message(self, **given):
        step = self.heard.pop(0) if self.heard else None
        if callable(step):
            step = step()
        return {"data": step} if step else None

    async def unsubscribe(self):
        self.closed = True

    async def aclose(self):
        self.closed = True


class Redis:
    """Un Redis qui ne sait que poser une clé si elle manque, la lire, la prolonger, la retirer."""

    def __init__(self):
        self.keys = {}

    async def set(self, key, value, nx=False, ex=None):
        if nx and key in self.keys:
            return None
        self.keys[key] = value
        return True

    async def get(self, key):
        return self.keys.get(key)

    async def expire(self, key, seconds):
        return key in self.keys

    async def delete(self, key):
        self.keys.pop(key, None)


def instance(mocker, monkeypatch):
    """Une instance qui écoute, un magasin vide, un moteur et un Redis factices."""
    monkeypatch.setattr(config, "BASE_URL", BASE)
    monkeypatch.setattr(config, "SLACK_CHART_IMAGES", False)
    monkeypatch.setattr(
        slack_ask, "workspace", {"url": "https://equipe.slack.com/", "bot": BOT, "bot_id": "B0BOT", "loop": None}
    )
    mocker.patch.object(slack_ask.uploads, "upload_file")
    monkeypatch.setattr(slack_people, "people", {})
    monkeypatch.setattr(slack_people, "home", {"team": "T0HOME"})
    monkeypatch.setattr(slack_ask, "following", {})
    # Why: remplacée sur le module asyncio lui-même, l'attente le serait pour tous les fils du processus de tests.
    module_copy(mocker, slack_ask, "time", sleep=mocker.MagicMock())
    module_copy(mocker, slack_ask, "asyncio", sleep=mocker.AsyncMock(return_value=None))
    mocker.patch.object(slack_ask, "generate_conversation_title")
    mocker.patch.object(slack_ask, "generate_conversation_tags")
    store = mocker.patch.object(slack_ask, "store", Store())
    runner = mocker.patch.object(slack_ask, "runner")
    runner.notify = mocker.AsyncMock()
    runner.subscribe, runner.is_done = mocker.AsyncMock(return_value=Signals()), mocker.AsyncMock(return_value=False)
    redis = Redis()
    mocker.patch.object(slack_ask, "get_redis", mocker.AsyncMock(return_value=redis))
    return mocker.MagicMock(store=store, runner=runner, redis=redis)
