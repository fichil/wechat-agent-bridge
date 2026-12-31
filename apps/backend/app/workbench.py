"""Cross-account activity and explicit manual recovery. All decisions are serialized by Store."""

import json
from typing import Literal
from pydantic import Field, BaseModel
from .role_models import PreferencesQuery, JsonRequest
from .conversations import ConversationError
from .role_storage import conflict


class ActivityQuery(JsonRequest):
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=40, ge=1, le=100)


class PauseRequest(PreferencesQuery):
    operation: Literal["pause", "inspect", "memory", "merge", "ignore"]
    through: int = Field(default=0, ge=0)


class PauseView(BaseModel):
    paused: bool
    count: int
    through: int


class Activity(BaseModel):
    account_id: str
    conversation_id: str
    name: str
    run_id: str | None
    started_at: str | None
    status: str
    delivery: str
    profile: str | None
    error: str | None
    steps: dict[str, str]
    enabled: bool
    manual: bool
    attention: bool
    memory_only: bool
    preview: str


class ActivityPage(BaseModel):
    items: list[Activity]
    more: bool


class Workbench:
    def _init_workbench(self):
        self.db.execute("""CREATE TABLE IF NOT EXISTS agent_arrivals(
            message_id TEXT PRIMARY KEY REFERENCES messages(message_id) ON DELETE CASCADE,
            account_id TEXT, conversation_id TEXT, decision TEXT)""")
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS agent_pause_range ON agent_arrivals(account_id,conversation_id,decision)"
        )

    def _manual_pause(self, aid, cid):
        return self.db.execute(
            "SELECT cutoff FROM agent_pauses WHERE account_id=? AND conversation_id=?", (aid, cid)
        ).fetchone()

    def _paused_arrival(self, aid, cid, mid):
        if (
            self._manual_pause(aid, cid)
            and not self.db.execute(
                "SELECT 1 FROM reply_triggers WHERE message_id=? UNION ALL "
                "SELECT 1 FROM group_message_eligibility WHERE message_id=?",
                (mid, mid),
            ).fetchone()
        ):
            self.db.execute("INSERT OR IGNORE INTO agent_arrivals VALUES(?,?,?,NULL)", (mid, aid, cid))

    def _resume_members(self, aid, cid):
        rows = self.db.execute(
            """SELECT m.*,m.rowid AS ai_ordinal,a.decision FROM agent_arrivals a
            JOIN messages m USING(message_id) WHERE a.account_id=? AND a.conversation_id=?
            AND a.decision IN ('memory','merge') ORDER BY a.rowid""",
            (aid, cid),
        ).fetchall()

        # Reserve the final eligible message for the one reply, even if context
        # after a group mention pushes the snapshot over a batch limit.
        if rows and rows[0]["decision"] == "merge":
            triggers = set(self._reply_ids(aid, cid, {r["message_id"] for r in rows}))
            for index in range(len(rows) - 1, -1, -1):
                if rows[index]["message_id"] in triggers:
                    rows.append(rows.pop(index))
                    break
        return rows

    def manual_pause(self, body):
        aid, cid, op = body.account_id, body.conversation_id, body.operation

        def write():
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                self._conversation(aid, cid)
                if not self._preferences(aid, cid)["ai_enabled"]:
                    raise ConversationError("ai_disabled", "请先在会话中开启 AI。", 409)
                before = self._manual_pause(aid, cid)
                if op == "pause" and not before:
                    if (
                        self.db.execute(
                            "SELECT 1 FROM ai_runs WHERE account_id=? AND conversation_id=? AND status IN ('running','queued','suspended')",
                            (aid, cid),
                        ).fetchone()
                        or self._delivery_blocked(aid, cid)
                        or self._resume_members(aid, cid)
                    ):
                        raise ConversationError("busy", "请先等待当前任务结束或核对发送结果。", 409)
                    self.db.execute(
                        "INSERT INTO agent_pauses VALUES(?,?,?)",
                        (aid, cid, self._ai_session(aid, cid)["paused"]),
                    )
                    self.db.execute(
                        "UPDATE ai_sessions SET paused=1 WHERE account_id=? AND conversation_id=?", (aid, cid)
                    )
                rows = self.db.execute(
                    "SELECT rowid,message_id FROM agent_arrivals WHERE account_id=? AND conversation_id=? AND decision IS NULL ORDER BY rowid",
                    (aid, cid),
                ).fetchall()
                through = rows[-1][0] if rows else 0
                if op in ("memory", "merge", "ignore"):
                    if not before or through != body.through:
                        conflict()
                    if op == "ignore":
                        self.db.executemany(
                            "INSERT OR REPLACE INTO ai_message_state(message_id,fingerprint,status) VALUES(?,'ignored','memorized')",
                            [(r[1],) for r in rows],
                        )
                    if op != "merge":
                        for table in ("reply_triggers", "group_message_eligibility"):
                            self.db.executemany(
                                "UPDATE "
                                + table
                                + " SET consumed_run_id=? WHERE message_id=? AND consumed_run_id IS NULL",
                                [(op, r[1]) for r in rows],
                            )
                    if op == "ignore":
                        self.db.execute(
                            "DELETE FROM agent_arrivals WHERE account_id=? AND conversation_id=?", (aid, cid)
                        )
                    else:
                        self.db.execute(
                            "UPDATE agent_arrivals SET decision=? WHERE account_id=? AND conversation_id=? AND decision IS NULL",
                            (op, aid, cid),
                        )
                    self.db.execute(
                        "DELETE FROM agent_pauses WHERE account_id=? AND conversation_id=?", (aid, cid)
                    )
                    self.db.execute(
                        "UPDATE ai_sessions SET paused=?,auto_pending=1 WHERE account_id=? AND conversation_id=?",
                        (before[0], aid, cid),
                    )
                view = dict(paused=bool(self._manual_pause(aid, cid)), count=len(rows), through=through)
                if op != "inspect":
                    event = self._ai_touch(aid, cid)
            if op != "inspect":
                self.notify(event)
            return view

        return self.call(write)

    def activity(self, body):
        def read():
            # One most recent task per conversation. An unresolved delivery outranks normal history.
            rows = self.db.execute(
                """WITH last AS (
              SELECT account_id,conversation_id,max(rowid) AS latest FROM ai_runs GROUP BY account_id,conversation_id)
              SELECT c.account_id,c.conversation_id,c.payload AS conv,r.run_id,r.payload AS run,p.ai_enabled,
                     h.cutoff IS NOT NULL AS manual,
                     EXISTS(SELECT 1 FROM deliveries d WHERE d.run_id=r.run_id AND d.status IN ('failed','unknown')) AS send_error
              FROM conversations c LEFT JOIN last l USING(account_id,conversation_id)
              LEFT JOIN ai_runs r ON r.rowid=l.latest
              LEFT JOIN conversation_preferences p ON p.account_id=c.account_id AND p.conversation_id=c.conversation_id
              LEFT JOIN agent_pauses h ON h.account_id=c.account_id AND h.conversation_id=c.conversation_id
              WHERE r.run_id IS NOT NULL OR p.ai_enabled=1
              ORDER BY send_error DESC,coalesce(r.status IN ('failed','conflicted'),0) DESC,manual DESC,
                       l.latest DESC,c.conversation_id LIMIT ? OFFSET ?""",
                (body.limit + 1, body.offset),
            )
            result = []
            for row in rows:
                if len(result) == body.limit:
                    return dict(items=result, more=True)
                run = json.loads(row["run"] or "{}")
                rid = row["run_id"]
                state = self._delivery_public(rid)["status"] if rid else "not_required"
                conv = json.loads(row["conv"])
                msg = self.db.execute(
                    "SELECT m.payload FROM messages m JOIN ai_run_messages rm USING(message_id) WHERE rm.run_id=? ORDER BY m.sort_key DESC LIMIT 1",
                    (rid,),
                ).fetchone()
                last = json.loads(msg[0]) if msg else {}
                content = last.get("content", {})
                preview = (
                    content.get("text")
                    or content.get("transcript")
                    or {"video": "[视频]", "image": "[图片]", "voice": "[语音]"}.get(last.get("type"), "")
                )
                result.append(
                    dict(
                        account_id=row["account_id"],
                        conversation_id=row["conversation_id"],
                        name=conv.get("name") or row["conversation_id"],
                        run_id=rid,
                        started_at=run.get("started_at"),
                        status=run.get("status", "idle"),
                        delivery=state,
                        profile=run.get("profile_name"),
                        error=run.get("message"),
                        steps=run.get("media_steps", {}),
                        enabled=bool(row["ai_enabled"]),
                        manual=bool(row["manual"]),
                        attention=bool(row["send_error"] or run.get("status") in ("failed", "conflicted")),
                        memory_only=run.get("processing_type") == "memory_backfill",
                        preview=preview[:160],
                    )
                )
            return dict(items=result, more=False)

        return self.call(read)
