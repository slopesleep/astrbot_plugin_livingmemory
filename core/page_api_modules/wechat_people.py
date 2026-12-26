"""只读管理视图：在现有来源上合并展示事实，不创建第二个记忆库。"""

from __future__ import annotations

import json

from ..memory_scope import adapter_sql
from ..wechat_memory import fact_key, facts, parse_origin, verified_source


async def person_page(engine, selected: str, page: int, query: str = "") -> dict:
    db = engine.db_connection
    predicate, args = adapter_sql("metadata")
    active = f"""
        FROM documents WHERE {predicate}
        AND json_valid(metadata)
        AND coalesce(json_extract(metadata, '$.status'), 'active')='active'
        AND json_extract(metadata, '$.superseded_by') IS NULL
        AND (instr(json_extract(metadata, '$.session_id'), '|private|')>0
             OR instr(json_extract(metadata, '$.session_id'), '|group|')>0)
    """
    people = {}
    scopes: dict[str, list[str]] = {}
    async with db.execute(
        f"""
        SELECT DISTINCT json_extract(metadata,'$.session_id'),
        coalesce(json_extract(metadata,'$.persona_id'),'') {active} ORDER BY 1,2
    """,
        args,
    ) as cursor:
        async for scope, persona in cursor:
            origin = parse_origin(scope)
            if not origin:
                continue
            owner = [*origin.owner, persona]
            key = json.dumps(owner, ensure_ascii=False, separators=(",", ":"))
            people[key] = {
                "id": key,
                "sender": origin.sender,
                "adapter": origin.adapter,
                "account": origin.account,
                "persona": persona,
            }
            scopes.setdefault(key, []).append(scope)
    if not selected:
        selected = next(iter(people), "")
    items: dict[str, dict] = {}
    if selected in people:
        sessions = scopes[selected]
        for start in range(0, len(sessions), 400):
            batch = sessions[start : start + 400]
            sql = f"""SELECT id, text, metadata, created_at {active}
                AND coalesce(json_extract(metadata,'$.persona_id'),'')=?
                AND json_extract(metadata,'$.session_id') IN ({",".join("?" for _ in batch)})
                ORDER BY id DESC"""
            async with db.execute(
                sql, [*args, people[selected]["persona"], *batch]
            ) as cursor:
                while rows := await cursor.fetchmany(200):
                    # 与模型召回共用原子生命周期，避免重新展示过期或已遗忘的细节。
                    atoms = await engine.agentic_service._agentic_atom_rows(
                        [r[0] for r in rows]
                    )
                    for doc_id, content, raw, created in rows:
                        meta = json.loads(raw)
                        source = verified_source(meta)
                        if not source:
                            continue
                        if doc_id in atoms or meta.get("atom_types"):
                            texts = [
                                r[2]
                                for r in engine.agentic_service._agentic_live_rows(
                                    atoms.get(doc_id, [])
                                )
                            ]
                        else:
                            texts = facts(content or "", meta)
                        for text in dict.fromkeys(texts):
                            key = fact_key(text)
                            if not key or query.casefold() not in key.casefold():
                                continue
                            item = items.setdefault(key, {"text": text, "sources": []})
                            item["sources"].append(
                                {
                                    "id": doc_id,
                                    "group": source.room,
                                    "at": meta.get("source_time_start")
                                    or meta.get("create_time")
                                    or created,
                                }
                            )
    result = sorted(
        items.values(), key=lambda x: max(s["id"] for s in x["sources"]), reverse=True
    )
    size = 20
    page = max(1, min(page, (len(result) + size - 1) // size))
    return {
        "people": list(people.values()),
        "selected": selected,
        "items": result[(page - 1) * size : page * size],
        "page": page,
        "pages": max(1, (len(result) + size - 1) // size),
        "total": len(result),
    }
