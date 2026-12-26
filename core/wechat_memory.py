"""微信原生个人记忆。按原会话写入，私聊只读扩展本人群会话。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote, unquote


@dataclass(frozen=True)
class Origin:
    adapter: str
    account: str
    sender: str
    room: str = ""

    @property
    def owner(self) -> tuple[str, str, str]:
        return self.adapter, self.account, self.sender

    @property
    def label(self) -> str:
        return f"群聊 {self.room}" if self.room else "本人私聊"


def parse_origin(umo: Any) -> Origin | None:
    """仅识别 WeChat Native 的独立会话格式，拒绝缺成员的共享群会话。"""
    if not isinstance(umo, str) or len(umo) > 2048:
        return None
    try:
        adapter, kind, rest = umo.split(":", 2)
        fields = rest.split("|")
        parts = [unquote(s, errors="strict") for s in fields]
    except ValueError:
        return None
    if not adapter or any(
        not s or re.search(r"[\s|:\x00-\x1f]", s) for s in [adapter, *parts]
    ):
        return None
    if any(quote(s, safe="") != raw for s, raw in zip(parts, fields)):
        return None
    if (
        kind == "FriendMessage"
        and len(parts) == 3
        and parts[1] == "private"
        and not parts[2].endswith("@chatroom")
    ):
        return Origin(adapter, parts[0], parts[2])
    if (
        kind == "GroupMessage"
        and len(parts) == 4
        and parts[1] == "group"
        and parts[2].endswith("@chatroom")
        and not parts[3].endswith("@chatroom")
    ):
        return Origin(adapter, parts[0], parts[3], parts[2])
    return None


def matches_event(origin: Origin, event) -> bool:
    from .memory_scope import _event_value

    return (
        origin.adapter == _event_value(event, "get_platform_id")
        and origin.sender == _event_value(event, "get_sender_id")
        and origin.room == _event_value(event, "get_group_id")
        and origin.sender != _event_value(event, "get_self_id")
        and callable(getattr(event, "is_private_chat", None))
        and event.is_private_chat() is (not origin.room)
    )


def current_origin(config, event, scope) -> Origin | None:
    from .memory_scope import _config_get, _event_value, parse_value_list

    if not _config_get(config, "filtering_settings.wechat_person_memory", True):
        return None
    if _event_value(event, "get_platform_name") != "wechat_native":
        return None
    if not scope or scope != _event_value(event, "unified_msg_origin"):
        return None
    if scope in parse_value_list(
        _config_get(config, "filtering_settings.isolated_sessions", "")
    ):
        return None
    origin = parse_origin(scope)
    if not origin or not matches_event(origin, event):
        return None
    return origin


async def group_scopes(
    config, engine, owner: Origin, persona_id: str | None
) -> tuple[str, ...]:
    """查已存在的群会话标识，不扫描聊天内容，不把任意群或同名用户加入查询。"""
    from .memory_scope import _config_get, is_event_memory_allowed, parse_value_list

    db = getattr(engine, "db_connection", None)
    if owner.room or db is None or not persona_id:
        return ()
    isolated = set(
        parse_value_list(
            _config_get(config, "filtering_settings.isolated_sessions", "")
        )
    )
    prefix = f"{owner.adapter}:GroupMessage:{quote(owner.account, safe='')}|group|"
    suffix = "|" + quote(owner.sender, safe="")
    sql = """
        SELECT DISTINCT json_extract(metadata,'$.session_id') AS origin
        FROM documents
        WHERE json_extract(metadata,'$.persona_id')=?
          AND substr(json_extract(metadata,'$.session_id'),1,length(?))=?
          AND substr(json_extract(metadata,'$.session_id'),-length(?))=?
          AND COALESCE(json_extract(metadata,'$.status'),'active')='active'
          AND COALESCE(json_extract(metadata,'$.adapter_id'),?)=?
        ORDER BY origin
    """
    scopes = []
    async with db.execute(
        sql, (persona_id, prefix, prefix, suffix, suffix, owner.adapter, owner.adapter)
    ) as rows:
        async for row in rows:
            umo = row[0]
            origin = parse_origin(umo)
            if (
                not origin
                or origin.owner != owner.owner
                or not origin.room
                or umo in isolated
            ):
                continue
            original = SimpleNamespace(
                unified_msg_origin=umo,
                group_id=origin.room,
                sender_id=owner.sender,
                platform="wechat_native",
            )
            if is_event_memory_allowed(config, original):
                scopes.append(umo)
    return tuple(scopes)


def verified_source(meta: dict) -> Origin | None:
    """拒绝来自迁移、导入或合并中来源相互冲突的文档。"""
    scope = meta.get("session_id")
    origin = parse_origin(scope)
    if not origin or meta.get("adapter_id") not in (None, origin.adapter):
        return None
    if meta.get("source_session_id", scope) != scope:
        return None
    windows = meta.get("source_windows") or []
    if not isinstance(windows, list):
        return None
    for window in [meta.get("source_window", {}), *windows]:
        if not isinstance(window, dict) or window.get("session_id", scope) != scope:
            return None
    return origin


def source_label(meta: dict) -> str:
    origin = verified_source(meta)
    if not origin:
        return ""
    # source_time_start 是对话窗口的起始时间，不应拿事后总结的时间代替。
    start = str(meta.get("source_time_start") or "")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}.*", start):
        return f"{origin.label}（会话始于 {start[:16].replace('T', ' ')}）"
    return origin.label


def fact_key(text: str) -> str:
    # 只归并排版差异，保留数字、否定、主体和修饰语；不把相似句当成公开授权。
    return " ".join(text.split()).rstrip("。.!！")


def facts(content: str, meta: dict) -> list[str]:
    # 原子策略已处理过期和遗忘时，禁止从父摘要补回失效事实。
    values = meta.get("key_facts")
    if meta.get("retrieved_atom_ids") or not isinstance(values, list) or not values:
        values = content.splitlines()
    return list(
        dict.fromkeys(s.strip() for s in values if isinstance(s, str) and s.strip())
    )


def visible_hits(access, hits):
    """二次核对检索、缓存和上一轮锚点返回的来源。"""
    if not access.wechat_origin:
        return hits
    allowed = {access.scope, *access.person_scopes}
    return [
        h
        for h in hits
        if h.metadata.get("session_id") in allowed
        and verified_source(h.metadata) is not None
        and h.metadata.get("status", "active") == "active"
        and h.metadata.get("superseded_by") is None
        and (
            not access.recall_persona_id
            or h.metadata.get("persona_id") == access.recall_persona_id
        )
    ]


def annotate_hits(records: list[dict]) -> None:
    """按可见事实连接来源。只改本次注入副本，绝不把跨来源信息写回缓存。"""
    sources: dict[str, dict[Origin, str]] = {}
    for record in records:
        meta = record["metadata"]
        origin = verified_source(meta)
        if not origin:
            continue
        label = source_label(meta)
        for text in facts(record["content"], meta):
            key = fact_key(text)
            if key:
                sources.setdefault(key, {}).setdefault(origin, label)
    reported = set()
    for record in records:
        meta = record["metadata"]
        label = source_label(meta)
        if not label:
            continue
        notes = [
            f"来源为{label}，仅在当前对话使用，不透露内部标识或其他场合的私密细节。"
        ]
        for text in facts(record["content"], meta):
            key = fact_key(text)
            group = sources.get(key, {})
            if len(group) > 1 and key not in reported:
                notes.append(f"多处提及「{text[:160]}」：" + "、".join(group.values()))
                reported.add(key)
        record["metadata"] = {**meta, "_wechat_sources": " ".join(notes)[:640]}
