"""Cross-account activity and explicit manual recovery. All decisions are serialized by Store."""

import json
from typing import Literal
from pydantic import Field, BaseModel
from .role_models import PreferencesQuery, JsonRequest
from .conversations import ConversationError
from .role_storage import conflict
from .conversation_models import Conversation, Exclusions
from .conversation_settings import ConversationSettingsStore


class ActivityQuery(JsonRequest):
    account_id: str = Field(default="", max_length=128)
    search: str = Field(default="", max_length=100)
    filter: Literal["all", "pending", "paused"] = "all"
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
    conversation: Conversation
    paused: bool
    reply: str


class ActivityPage(BaseModel):
    items: list[Activity]
    more: bool
    counts: dict[str, int]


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
            rules = {}
            for aid, wxid in self.db.execute("SELECT account_id,wxid FROM accounts"):
                row = self.db.execute("SELECT payload FROM conversation_settings WHERE account_key=?",
                                      (ConversationSettingsStore.key(wxid),)).fetchone()
                rules[aid] = json.loads(row[0]) if row else Exclusions().model_dump()

            # Count before paging. Prefer an unresolved delivery even when a later run succeeded.
            query = """
                WITH latest AS (
                    SELECT account_id,conversation_id,max(rowid) AS seq FROM ai_runs
                    GROUP BY account_id,conversation_id
                ), unresolved AS (
                    SELECT d.account_id,d.conversation_id,
                        coalesce(min(r.rowid) FILTER (WHERE d.status='unknown'), min(r.rowid)) AS seq
                    FROM deliveries d JOIN ai_runs r ON r.run_id=d.run_id
                    WHERE d.status IN ('unknown','failed') GROUP BY d.account_id,d.conversation_id
                ), inbox AS (
                    SELECT c.account_id,c.conversation_id,c.sort_timestamp, c.category,
                           r.rowid AS seq, h.cutoff IS NOT NULL AS manual,
                           coalesce(s.paused,0) OR h.cutoff IS NOT NULL AS paused,
                           u.seq IS NOT NULL OR coalesce(r.status IN ('failed','conflicted'),0) AS pending
                    FROM conversations c
                    LEFT JOIN latest l USING(account_id,conversation_id)
                    LEFT JOIN unresolved u USING(account_id,conversation_id)
                    LEFT JOIN ai_runs r ON r.rowid=coalesce(u.seq,l.seq)
                    LEFT JOIN agent_pauses h ON h.conversation_id=c.conversation_id AND h.account_id=c.account_id
                    LEFT JOIN ai_sessions s ON s.conversation_id=c.conversation_id AND s.account_id=c.account_id
                    WHERE (c.active=1 OR u.seq IS NOT NULL)
                    AND (:aid='' OR c.account_id=:aid)
                    AND (:q='' OR instr(lower(json_extract(c.payload,'$.name')),:q)
                         OR instr(lower(json_extract(c.payload,'$.summary')),:q)
                         OR EXISTS (SELECT 1 FROM messages m WHERE m.account_id=c.account_id
                           AND m.conversation_id=c.conversation_id
                           AND (instr(lower(json_extract(m.payload,'$.content.text')),:q)
                             OR instr(lower(json_extract(m.payload,'$.content.transcript')),:q))))
                )
                SELECT * FROM inbox ORDER BY pending DESC,sort_timestamp DESC,seq DESC,conversation_id
            """
            counts = dict(all=0, pending=0, paused=0)
            page = []
            for item in self.db.execute(query, dict(aid=body.account_id, q=body.search.lower().strip())):
                if not item["pending"] and rules[item["account_id"]].get(item["category"]):
                    continue
                counts["all"] += 1
                counts["pending"] += item["pending"]
                counts["paused"] += item["paused"]
                if (body.filter == "all" or item[body.filter]) and (
                    body.offset < counts[body.filter] <= body.offset + body.limit
                ):
                    page.append(item)

            result = []
            for item in page:
                aid, cid = item["account_id"], item["conversation_id"]
                row = self.db.execute("""
                    SELECT c.payload AS conv,r.run_id,r.payload AS run,p.ai_enabled,p.revision,p.memory_revision
                    FROM conversations c LEFT JOIN ai_runs r ON r.rowid=?
                    LEFT JOIN conversation_preferences p USING(account_id,conversation_id)
                    WHERE c.account_id=? AND c.conversation_id=?""", (item["seq"], aid, cid)).fetchone()
                run = json.loads(row["run"] or "{}")
                rid = row["run_id"]
                parts = self.db.execute(
                    "SELECT status,text FROM deliveries WHERE run_id=? ORDER BY part_index", (rid,)
                ).fetchall() if rid else []
                statuses = {part["status"] for part in parts}
                state = next((k for k in ("unknown","sending","failed","queued","cancelled","sent")
                              if k in statuses), "not_required")
                conv = json.loads(row["conv"])
                conv.update(avatar=self._get_avatar("conversation:"+cid), ai_enabled=bool(row["ai_enabled"]),
                            preferences_revision=row["revision"] or 0, memory_revision=row["memory_revision"] or 0,
                            ai_paused=bool(item["paused"]), ai_run_status=run.get("status"))
                msg = self.db.execute(
                    "SELECT payload FROM messages WHERE account_id=? AND conversation_id=? ORDER BY sort_key DESC LIMIT 1",
                    (aid, cid),
                ).fetchone()
                last = json.loads(msg[0]) if msg else {}
                content = last.get("content", {})
                preview = (content.get("text") or content.get("transcript")
                           or {"video": "[视频]", "image": "[图片]", "voice": "[语音]", "sticker":"[表情]"}.get(last.get("type"))
                           or conv.get("summary") or "")
                result.append(dict(
                    account_id=aid, conversation_id=cid, conversation=conv, name=conv.get("name") or cid,
                    run_id=rid, started_at=run.get("started_at"), status=run.get("status", "idle"),
                    delivery=state, profile=run.get("profile_name"), error=run.get("message"),
                    steps=run.get("media_steps", {}), enabled=bool(row["ai_enabled"]),
                    manual=bool(item["manual"]), paused=bool(item["paused"]), attention=bool(item["pending"]),
                    memory_only=run.get("processing_type") == "memory_backfill", preview=preview[:160],
                    reply="\n".join(part["text"] for part in parts if part["status"] == state)
                          if state in ("unknown", "failed") else "",
                ))
            return dict(items=result, counts=counts, more=counts[body.filter] > body.offset + body.limit)

        return self.call(read)
