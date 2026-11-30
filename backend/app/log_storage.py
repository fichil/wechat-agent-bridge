"""Bounded diagnostic archive, using the existing SQLite owner thread."""
from datetime import datetime, timezone, timedelta
import hashlib
import json
import time
from uuid import uuid4
from .conversations import ConversationError
from .diagnostics import sanitize

LOG_LIMIT = 512 * 1024 * 1024
LOG_SCHEMA = (
    "CREATE TABLE diagnostic_logs(log_id TEXT PRIMARY KEY, account_id TEXT, conversation_id TEXT, category TEXT NOT NULL, task_id TEXT, started_at TEXT NOT NULL, updated_at TEXT NOT NULL, status TEXT NOT NULL, active INTEGER NOT NULL, merge_key TEXT, payload TEXT NOT NULL)",
    "CREATE TABLE diagnostic_details(log_id TEXT PRIMARY KEY REFERENCES diagnostic_logs ON DELETE CASCADE, payload TEXT NOT NULL, size_bytes INTEGER NOT NULL)",
    "CREATE INDEX logs_account_order ON diagnostic_logs(account_id,category,updated_at DESC,log_id DESC)",
    "CREATE INDEX logs_task ON diagnostic_logs(task_id)",
    "CREATE INDEX logs_merge ON diagnostic_logs(merge_key)",
)

def stamp():
    return datetime.now(timezone.utc).isoformat()

def pack(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)

class LogStoreMixin:
    log_warning = None
    log_limit = LOG_LIMIT

    def _log_indexes(self):
        # Additive indexes are safe for v11-compatible rollback releases too.
        self.db.execute('CREATE INDEX IF NOT EXISTS logs_detail_sizes ON diagnostic_details(log_id,size_bytes)')
        self.db.execute('CREATE INDEX IF NOT EXISTS logs_retention ON diagnostic_logs(active,updated_at,log_id)')
        self.db.execute('CREATE INDEX IF NOT EXISTS logs_merge_recent ON diagnostic_logs(merge_key,active,updated_at DESC)')
        self._log_retention_due = 0

    def _log_size(self):
        return self.db.execute('SELECT COALESCE(SUM(size_bytes),0) FROM diagnostic_details INDEXED BY logs_detail_sizes').fetchone()[0]

    def _log_put(self, summary, details=None, merge_key=None):
        if summary.get('account_id') and not self.db.execute('SELECT 1 FROM accounts WHERE account_id=?', (summary['account_id'],)).fetchone():
            return None
        identity = summary.get("log_id")
        old = self.db.execute("SELECT payload FROM diagnostic_logs WHERE log_id=?", (identity,)).fetchone() if identity else None
        if identity and not old and not summary.get('category'):
            return None  # A late HTTP capture must not recreate a deleted log/details row.
        if merge_key and not old:
            old = self.db.execute("SELECT payload FROM diagnostic_logs WHERE merge_key=? AND active=0 ORDER BY updated_at DESC LIMIT 1", (merge_key,)).fetchone()
        value = json.loads(old[0]) if old else dict(log_id=identity or uuid4().hex, started_at=stamp(), count=0)
        previous_update = datetime.fromisoformat(value['updated_at']) if old else None
        if merge_key:
            value["count"] += 1
        elif not old:
            value["count"] = 1
        value.update(summary)
        value["updated_at"] = stamp()
        # Clear snapshots use this timestamp as the row's update token. A coarse
        # or backward-moving clock must not make a later write look unchanged.
        if previous_update and datetime.fromisoformat(value['updated_at']) <= previous_update:
            value['updated_at'] = (previous_update + timedelta(microseconds=1)).isoformat()
        value.setdefault("status", "completed")
        value.setdefault("category", "source")
        value.setdefault("operation", "unknown")
        if value.get("conversation_id") and not value.get("conversation_name"):
            row = self.db.execute("SELECT payload FROM conversations WHERE account_id=? AND conversation_id=?", (value.get("account_id"),value["conversation_id"])).fetchone()
            if row:
                value["conversation_name"] = json.loads(row[0]).get("name")
        active = value["status"] == "running" or value.get("application_status") in ("queued", "running", "suspended")
        self.db.execute("INSERT INTO diagnostic_logs VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(log_id) DO UPDATE SET updated_at=excluded.updated_at,status=excluded.status,active=excluded.active,payload=excluded.payload",
            (value["log_id"], value.get("account_id"), value.get("conversation_id"), value["category"], value.get("task_id"), value["started_at"], value["updated_at"], value["status"], int(active), merge_key, pack(value)))
        if details is not None:
            encoded = pack(details)
            self.db.execute("INSERT OR REPLACE INTO diagnostic_details VALUES(?,?,?)", (value["log_id"], encoded, len(encoded.encode())))
        return value["log_id"]

    def _log_prune(self):
        budget = 200
        current = time.monotonic()
        if current >= self._log_retention_due:
            cutoff = (datetime.now(timezone.utc)-timedelta(days=7)).isoformat()
            expired = self.db.execute('SELECT log_id FROM diagnostic_logs WHERE active=0 AND updated_at<? ORDER BY updated_at,log_id LIMIT ?', (cutoff,budget)).fetchall()
            self.db.executemany('DELETE FROM diagnostic_logs WHERE log_id=?', expired)
            budget -= len(expired)
            self._log_retention_due = current+60
        total = self._log_size()
        if budget and total > self.log_limit:
            removed = 0
            for row in self.db.execute("SELECT l.log_id,d.size_bytes FROM diagnostic_logs l JOIN diagnostic_details d INDEXED BY logs_detail_sizes USING(log_id) WHERE active=0 ORDER BY l.updated_at,l.log_id LIMIT ?", (budget,)).fetchall():
                self.db.execute("DELETE FROM diagnostic_logs WHERE log_id=?", (row[0],))
                total -= row[1]
                removed += 1
                if total <= self.log_limit:
                    break
            if removed:
                self.db.execute("INSERT OR REPLACE INTO metadata VALUES('logs_capacity_pruned',?)", (stamp(),))

    def log_write(self, summary, details=None, merge_key=None):
        result = self.log_write_many([(summary, details, merge_key)])
        return result[0] if result else None

    def log_write_many(self, entries):
        # Diagnostic failures are isolated from model and source operations.
        try:
            entries = [(sanitize(summary),sanitize(details),key) for summary,details,key in entries]
            def write(batch, queued):
                started = time.monotonic()
                with self.db:
                    identities = [self._log_put(*entry) for entry in batch]
                    self._log_prune()
                    timing = dict(log_queue_wait=round((started-queued)*1000,3), log_write=round((time.monotonic()-started)*1000,3))
                    for identity in set(identities)-{None}:
                        row = self.db.execute('SELECT payload FROM diagnostic_logs WHERE log_id=?',(identity,)).fetchone()
                        if row:
                            value = json.loads(row[0])
                            value['timings_ms'] = {**value.get('timings_ms',{}), **timing}
                            self.db.execute('UPDATE diagnostic_logs SET payload=? WHERE log_id=?',(pack(value),identity))
                for aid in {entry[0].get('account_id') for entry in batch}:
                    self.notify(dict(type="changed", account_id=aid, resources=["logs"]))
                return identities
            result = []
            # Bounded transactions give business SQL an opportunity between batches.
            for offset in range(0,len(entries),20):
                result.extend(self.call(write,entries[offset:offset+20],time.monotonic()))
            return result
        except Exception:
            self.log_warning = "日志记录异常，部分诊断信息未保存；业务任务结果以任务记录为准。"
            return None

    def log_application(self, task_id, task, category="ai"):
        try:
            def write():
                nonlocal task
                if task.get('run_id'):
                    # Chat and speech workers can finish in either order. Read the
                    # committed state on the SQL owner thread instead of reviving
                    # an active log from an older worker snapshot.
                    row = self.db.execute('SELECT payload FROM ai_runs WHERE run_id=?', (task_id,)).fetchone()
                    if row is None: return
                    task = {**task, **json.loads(row[0])}
                if task.get('account_id') and not self.db.execute('SELECT 1 FROM accounts WHERE account_id=?', (task['account_id'],)).fetchone(): return
                with self.db:
                    rows = self.db.execute("SELECT payload FROM diagnostic_logs WHERE task_id=?", (task_id,)).fetchall()
                    progress = {k:task.get(k) for k in ('role_card_change','processing_type','round_id','trigger_reason','batch_index','round_message_count','round_completed_count','round_final','chose_silence','max_retries','next_retry_at','http_attempt_count','split_reason') if k in task}
                    if not rows:
                        value = {k:task.get(k) for k in ("account_id", "conversation_id", "trigger", "started_at", "profile_id")}
                        value.update(category=category, operation=task.get("operation", "conversation"), task_id=task_id,
                            status="failed" if task.get("error") else "completed", application_status=task["status"],
                            error=task.get("error"), message=task.get("message"))
                        value.update(progress)
                        self._log_put(sanitize(value), dict(note="本任务没有发起模型 HTTP 请求。", application_result=sanitize(task)))
                    else:
                        for row in rows:
                            value = json.loads(row[0])
                            self._log_put(dict(log_id=value["log_id"], application_status=task["status"], **progress,
                                timings_ms={**task.get('timings_ms', {}), **value.get('timings_ms', {})},
                                profile_id=value.get("profile_id") or task.get("profile_id")))
                    self._log_prune()
                self.notify(dict(type="changed", account_id=task.get("account_id"), resources=["logs"]))
            self.call(write)
        except Exception:
            self.log_warning = "日志记录异常，部分诊断信息未保存；业务任务结果以任务记录为准。"

    def _log_migrate(self):
        for table in ("ai_runs", "api_tasks"):
            for row in self.db.execute("SELECT payload FROM "+table).fetchall():
                task = json.loads(row[0])
                last_time=task.get("completed_at") or task.get("started_at")
                if last_time and datetime.fromisoformat(last_time.replace("Z","+00:00")) < datetime.now(timezone.utc)-timedelta(days=7):
                    continue
                tid = task.get("run_id") or task["task_id"]
                value = {k:task.get(k) for k in ("account_id", "conversation_id", "started_at", "profile_id", "profile_revision", "trigger", "error", "message")}
                profile = task.get("profile") or {}
                if not profile and task.get("profile_id") and task.get("profile_revision"):
                    found = self.db.execute("SELECT name,provider,model,protocol,revision FROM api_profiles WHERE profile_id=? AND revision=?", (task["profile_id"],task["profile_revision"])).fetchone()
                    profile = dict(found) if found else {}
                value.update(log_id="legacy:"+tid, category="ai", operation=task.get("operation", "conversation"), task_id=tid,
                    legacy=True, status="failed" if task.get("error") else "running" if task["status"] in ("queued","running") else "completed",
                    application_status=task["status"], profile_name=profile.get("name"), provider=profile.get("provider"), model=profile.get("model"), protocol=profile.get("protocol"))
                identity=self._log_put(sanitize(value), dict(note="历史任务：请求 JSON、原始响应和输入快照未记录。", application_result=sanitize(task)))
                if last_time:
                    stored=json.loads(self.db.execute("SELECT payload FROM diagnostic_logs WHERE log_id=?",(identity,)).fetchone()[0])
                    stored["updated_at"]=last_time
                    self.db.execute("UPDATE diagnostic_logs SET updated_at=?,payload=? WHERE log_id=?",(last_time,pack(stored),identity))

    def _log_recover(self):
        for row in self.db.execute("SELECT payload FROM diagnostic_logs WHERE active=1").fetchall():
            value = json.loads(row[0])
            application = None
            for table, key in (("ai_runs","run_id"),("api_tasks","task_id")):
                task = self.db.execute(f"SELECT payload FROM {table} WHERE {key}=?",(value.get("task_id"),)).fetchone()
                if task:
                    raw = json.loads(task[0])
                    application = "interrupted" if raw.get("error")=="ai_interrupted" else raw["status"]
                    break
            value["application_status"] = application or "interrupted"
            if value["status"] == "running":
                value.update(status="interrupted", error="log_interrupted", message="服务在记录响应完成前停止；未自动重发。")
            self._log_put(value)
        self._log_prune()

    def logs(self, query):
        def read():
            self._account(query.account_id)
            with self.db:
                self._log_prune()
            filters = query.model_dump(mode="json", exclude={"cursor", "page_size"})
            fingerprint = hashlib.sha256(pack(filters).encode()).hexdigest()
            anchor = self._decode(query.cursor, query.account_id, None, "logs")
            if anchor and anchor.get("filters") != fingerprint:
                raise ConversationError("cursor_expired", "筛选条件已改变，请重新加载。", 409)
            where, args = ["category=?"], [query.category]
            if query.scope == "global": where.append("account_id IS NULL")
            elif query.scope == "account": where.append("account_id=?"); args.append(query.account_id)
            else: where.append("(account_id=? OR account_id IS NULL)"); args.append(query.account_id)
            for field in ("conversation_id", "status"):
                if getattr(query, field): where.append(field+"=?"); args.append(getattr(query,field))
            if query.profile_id: where.append("json_extract(payload,'$.profile_id')=?"); args.append(query.profile_id)
            for field, op in (("since",">="),("until","<=")):
                if getattr(query,field): where.append("julianday(started_at)"+op+"julianday(?)"); args.append(getattr(query,field).isoformat())
            if anchor: where.append("(updated_at,log_id)<(?,?)"); args.extend(anchor["after"])
            rows = self.db.execute("SELECT payload FROM diagnostic_logs WHERE "+" AND ".join(where)+" ORDER BY updated_at DESC,log_id DESC LIMIT ?", (*args,query.page_size+1)).fetchall()
            items = [json.loads(r[0]) for r in rows[:query.page_size]]
            cursor = None
            if len(rows)>query.page_size:
                with self.db: cursor=self._cursor(query.account_id,None,"logs",dict(filters=fingerprint,after=[items[-1]["updated_at"],items[-1]["log_id"]]))
            trimmed=self.db.execute("SELECT value FROM metadata WHERE key='logs_capacity_pruned'").fetchone()
            return dict(items=items,next_cursor=cursor,warning=self.log_warning or ("日志容量曾达到上限，已提前清理最旧记录。最近清理："+trimmed[0] if trimmed else None),
                size_bytes=self._log_size(),limit_bytes=self.log_limit)
        return self.call(read)

    def log_detail(self, aid, identity):
        def read():
            self._account(aid)
            row=self.db.execute("SELECT l.payload,d.payload FROM diagnostic_logs l JOIN diagnostic_details d USING(log_id) WHERE l.log_id=? AND (l.account_id=? OR l.account_id IS NULL)",(identity,aid)).fetchone()
            if row is None: raise ConversationError("log_not_found","日志不存在、已清理或不属于当前账号。",404)
            value=json.loads(row[0]); details=json.loads(row[1])
            details['timings_ms'] = {**details.get('timings_ms',{}), **value.get('timings_ms',{})}
            if value.get("task_id"):
                for table, key in (("ai_runs","run_id"),("api_tasks","task_id")):
                    task=self.db.execute(f"SELECT payload FROM {table} WHERE {key}=?",(value["task_id"],)).fetchone()
                    if task:
                        raw=json.loads(task[0]); details["application_result"]=sanitize(raw)
                        value["application_status"]="interrupted" if raw.get("error")=="ai_interrupted" else raw["status"]
                        break
            return dict(value, details=details)
        return self.call(read)

    def clear_logs(self, aid, scope):
        from .log_clear import clear_batches
        task, targets = self.begin_log_clear(aid, scope)
        for batch in clear_batches(targets):
            task = self.log_clear_batch(task, batch)
        if not targets:
            task = self.log_clear_batch(task, [])
        return dict(deleted_count=task["deleted_count"])

    def _save_log_clear(self, task):
        self.db.execute("INSERT OR REPLACE INTO sync_jobs VALUES(?,?,?,?,?)",
            (task["task_id"], task["account_id"], "log_clear", pack(task), time.time()))

    def begin_log_clear(self, aid, scope):
        def begin():
            self._account(aid)
            where, args = ("l.account_id IS NULL", ()) if scope == "global" else ("l.account_id=?", (aid,))
            targets = [tuple(row) for row in self.db.execute(
                "SELECT l.log_id,l.updated_at,COALESCE(d.size_bytes,0) FROM diagnostic_logs l "
                "LEFT JOIN diagnostic_details d INDEXED BY logs_detail_sizes USING(log_id) WHERE l.active=0 AND " + where + " ORDER BY l.log_id", args)]
            task = dict(task_id=uuid4().hex, account_id=None if scope == "global" else aid, scope=scope,
                status="queued", total_count=len(targets), processed_count=0, deleted_count=0,
                started_at=stamp(), completed_at=None, error=None, message=None)
            with self.db:
                self._save_log_clear(task)
                self.db.execute("DELETE FROM sync_jobs WHERE kind='log_clear' AND updated_at<? AND json_extract(payload,'$.status') NOT IN ('queued','running')", (time.time()-86400,))
            return task, targets
        return self.call(begin)

    def log_clear_task(self, aid, scope, task_id=None):
        def read():
            self._account(aid)
            where, args = ("account_id IS NULL", []) if scope == "global" else ("account_id=?", [aid])
            if task_id:
                where += " AND task_id=?"
                args.append(task_id)
            row = self.db.execute("SELECT payload FROM sync_jobs WHERE kind='log_clear' AND " + where +
                " ORDER BY updated_at DESC LIMIT 1", args).fetchone()
            if row is None and task_id:
                raise ConversationError("task_not_found", "清理任务不存在或已过期。", 404)
            return json.loads(row[0]) if row else None
        return self.call(read)

    def log_clear_batch(self, task, targets):
        def clear():
            if task["account_id"]:
                self._account(task["account_id"])
            value = dict(task)
            with self.db:
                where, args = ("account_id IS NULL", ()) if task["scope"] == "global" else ("account_id=?", (task["account_id"],))
                cursor = self.db.executemany("DELETE FROM diagnostic_logs WHERE log_id=? AND updated_at=? AND active=0 AND " + where,
                    [(identity, updated, *args) for identity, updated, _ in targets])
                value["processed_count"] += len(targets)
                value["deleted_count"] += max(0, cursor.rowcount)
                value["status"] = "completed" if value["processed_count"] == value["total_count"] else "running"
                if value["status"] == "completed":
                    value["completed_at"] = stamp()
                self._save_log_clear(value)
            return value
        result = self.call(clear)
        resources = ["log_clear_tasks"] + (["logs"] if result["status"] == "completed" else [])
        self.notify(dict(type="changed", account_id=task["account_id"], resources=resources))
        return result

    def fail_log_clear(self, task_id, code):
        def fail():
            row = self.db.execute("SELECT payload FROM sync_jobs WHERE kind='log_clear' AND task_id=?", (task_id,)).fetchone()
            if not row:
                return None
            task = json.loads(row[0])
            if task["status"] not in ("queued", "running"):
                return task
            task.update(status="failed", error=code, completed_at=stamp(),
                message="清理中断，已完成的删除已保留，可重新发起清理。" if code == "log_clear_interrupted" else "清理失败，已完成的删除已保留，可重新发起清理。")
            with self.db:
                self._save_log_clear(task)
            return task
        result = self.call(fail)
        if result:
            self.notify(dict(type="changed", account_id=result["account_id"], resources=["log_clear_tasks", "logs"]))
        return result

    def ai_session_list(self, aid):
        def read():
            self._account(aid)
            items=[]
            for row in self.db.execute("SELECT conversation_id,payload FROM conversations WHERE account_id=? AND COALESCE(json_extract(payload,'$.is_container'),0)=0 ORDER BY sort_timestamp DESC",(aid,)):
                cid=row[0]; p=self._preferences(aid,cid)
                items.append(dict(account_id=aid,conversation_id=cid,name=json.loads(row[1])["name"],ai_enabled=p["ai_enabled"],memory_revision=p["memory_revision"],paused=bool(self._ai_session(aid,cid)["paused"]),**self._ai_counts(aid,cid)))
            return dict(items=items)
        return self.call(read)

    def ai_pending_messages(self, query):
        def read():
            aid,cid=query.account_id,query.conversation_id
            self._conversation(aid,cid)
            anchor=self._decode(query.cursor,aid,cid,"ai_messages")
            if anchor and anchor.get("status") != query.status: raise ConversationError("cursor_expired","筛选已改变，请重新加载。",409)
            items=[]; vision=self._ai_vision(aid,cid)
            for row in self.db.execute("SELECT * FROM messages WHERE account_id=? AND conversation_id=? AND (sort_key,message_id)>(?,?) ORDER BY sort_key,message_id",(aid,cid,*(anchor.get("after") or ["",""]))):
                state=self._ai_item(row,vision)[3]
                if state["status"]=="memorized" or (query.status and state["status"]!=query.status): continue
                items.append({**json.loads(row["payload"]),"ai_state":state})
                if len(items)>query.page_size: break
            cursor=None
            if len(items)>query.page_size:
                items=items[:query.page_size]
                with self.db: cursor=self._cursor(aid,cid,"ai_messages",dict(status=query.status,after=[items[-1]["sort_key"],items[-1]["message_id"]]))
            return dict(items=items,next_cursor=cursor)
        return self.call(read)
