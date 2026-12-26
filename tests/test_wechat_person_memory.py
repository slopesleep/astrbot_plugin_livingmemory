"""Regression cases for private/group boundaries, with a local SQLite and FAISS stack."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from astrbot.api.platform import MessageType
from astrbot_plugin_livingmemory.core.base.config_manager import ConfigManager
from astrbot_plugin_livingmemory.core.memory_scope import (
    is_event_memory_allowed,
    resolve_event_memory_access,
)
from astrbot_plugin_livingmemory.core.page_api import PluginPageApi
from astrbot_plugin_livingmemory.core.page_api_modules.wechat_people import person_page
from astrbot_plugin_livingmemory.core.tools.memory_agentic_search_tool import (
    AgenticMemorySearchTool,
)
from astrbot_plugin_livingmemory.core.tools.memory_evidence_reader import (
    read_memory_evidence_core,
)
from astrbot_plugin_livingmemory.core.tools.memory_search_tool import MemorySearchTool
from astrbot_plugin_livingmemory.core.wechat_memory import (
    annotate_hits,
    current_origin,
    facts,
    parse_origin,
    verified_source,
    visible_hits,
)
from quart import Quart

from tests.integration import test_real_db_end_to_end as db_tests

real_db_stack = db_tests.real_db_stack

DM = "wx:FriendMessage:robot|private|alice"
ROOM = "wx:GroupMessage:robot|group|A%40chatroom|alice"
OTHER = ROOM.replace("A%40", "B%40")
BOB = ROOM.replace("alice", "bob")
PERSONA = "persona-real"


def event(scope):
    origin = parse_origin(scope)
    e = db_tests._TestEvent(scope, "kitten")
    e.get_platform_name = lambda: "wechat_native"
    e.get_platform_id = lambda: origin.adapter
    e.get_sender_id = lambda: origin.sender
    e.get_group_id = lambda: origin.room
    e.is_private_chat = lambda: not origin.room
    e.get_message_type = lambda: (
        MessageType.GROUP_MESSAGE if origin.room else MessageType.FRIEND_MESSAGE
    )
    return e


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "wx:GroupMessage:robot|group|A%40chatroom",
        ROOM + "|x",
        ROOM.replace("alice", "%61lice"),
        DM.replace("alice", "a%7Cb"),
        DM.replace("alice", "a%ff"),
        DM.replace("alice", "%0A"),
    ],
)
def test_untrusted_ids(value):
    assert parse_origin(value) is None


def test_identity_checks_and_switch():
    e = event(DM)
    assert current_origin({}, e, DM).owner == parse_origin(ROOM).owner
    assert (
        current_origin({"filtering_settings": {"wechat_person_memory": False}}, e, DM)
        is None
    )
    e.get_sender_id = lambda: "bob"
    assert not is_event_memory_allowed({}, e)
    assert current_origin({}, e, DM) is None
    e = event(ROOM)
    e.get_group_id = lambda: "B@chatroom"
    assert current_origin({}, e, ROOM) is None
    assert not verified_source(
        {"session_id": ROOM, "source_windows": [{"session_id": DM}]}
    )
    assert not verified_source({"session_id": ROOM, "source_session_id": DM})


def test_fact_labels_never_import_parent_text_or_modify_cache():
    meta = {"session_id": ROOM, "key_facts": ["stale"], "retrieved_atom_ids": [11]}
    assert facts("active", meta) == ["active"]
    rows = [
        {"content": "active", "metadata": meta},
        {"content": "active。", "metadata": {"session_id": DM}},
    ]
    annotate_hits(rows)
    assert "多处提及" in rows[0]["metadata"]["_wechat_sources"]
    assert "_wechat_sources" not in meta
    assert "stale" not in rows[0]["metadata"]["_wechat_sources"]
    rows[1]["metadata"] = {
        "session_id": ROOM,
        "source_time_start": "2026-12-21T09:30:00",
    }
    annotate_hits(rows)
    assert "多处提及" not in rows[0]["metadata"]["_wechat_sources"]
    assert "2026-12-21 09:30" in rows[1]["metadata"]["_wechat_sources"]


async def seed(engine):
    for scope, detail, persona in [
        (DM, "布丁", PERSONA),
        (ROOM, "照片", PERSONA),
        (OTHER, "公园", PERSONA),
        (BOB, "小红", PERSONA),
        (ROOM.replace("robot", "other"), "其他账号", PERSONA),
        (ROOM.replace("wx:", "other:"), "其他实例", PERSONA),
        (ROOM, "其他人格", "other"),
    ]:
        await engine.add_memory(
            content="kitten " + detail,
            session_id=scope,
            persona_id=persona,
            importance=0.9,
            metadata={
                "source_session_id": scope,
                "topics": ["kitten"],
                "key_facts": ["买了一只猫", detail],
                "source_time_start": "2026-12-20T08:00:00",
            },
        )


@pytest.mark.asyncio
async def test_private_recall_is_one_way_and_never_extends_writes(real_db_stack):
    engine = real_db_stack["memory_engine"]
    await seed(engine)
    handler = real_db_stack["event_handler"]

    async def access(scope=DM, **filters):
        return await resolve_event_memory_access(
            ConfigManager({"filtering_settings": filters}),
            handler.context,
            event(scope),
            read_engine=engine,
        )

    a = await access()
    assert set(a.extra_read_scopes) == {ROOM, OTHER}
    assert a.scope == DM and a.profile_scope(event(DM)) == DM
    assert not (await access(ROOM)).extra_read_scopes
    assert not (await access(wechat_person_memory=False)).extra_read_scopes
    assert not (await access(isolated_sessions=DM)).extra_read_scopes
    assert (await access(isolated_sessions=ROOM)).extra_read_scopes == [OTHER]
    assert (await access(group_blacklist=["B@chatroom"])).extra_read_scopes == [ROOM]
    assert not (await access(use_persona_filtering=False)).extra_read_scopes
    for mode in ["user", "global"]:
        assert not (await access(memory_scope_mode=mode)).extra_read_scopes
    for settings in [
        {"channel_memory": {"enabled": True}},
        {"access_control": {"whitelist_enabled": True, "allowed_ids": DM}},
    ]:
        isolated = await resolve_event_memory_access(
            ConfigManager(settings), handler.context, event(DM), read_engine=engine
        )
        assert isolated.allowed and not isolated.extra_read_scopes
    assert not (
        await resolve_event_memory_access({}, handler.context, event(DM))
    ).extra_read_scopes
    assert not visible_hits(
        await access(ROOM),
        [SimpleNamespace(metadata={"session_id": DM, "persona_id": PERSONA})],
    )


@pytest.mark.asyncio
async def test_real_recall_injection_and_dashboard(real_db_stack):
    engine = real_db_stack["memory_engine"]
    await seed(engine)
    handler = real_db_stack["event_handler"]

    async def recall(scope):
        req = SimpleNamespace(
            prompt="kitten", system_prompt="", contexts=[], extra_user_content_parts=[]
        )
        await handler.handle_memory_recall(event(scope), req)
        return "\n".join(x.text for x in req.extra_user_content_parts)

    private = await recall(DM)
    for value in (
        "布丁",
        "照片",
        "公园",
        "多处提及",
        "本人私聊",
        "A@chatroom",
        "B@chatroom",
    ):
        assert value in private
    assert all(x not in private for x in ("小红", "其他账号", "其他实例", "其他人格"))
    for scope, expected, hidden in [
        (ROOM, "照片", ["布丁", "公园", "小红", "本人私聊", "B@chatroom"]),
        (OTHER, "公园", ["布丁", "照片", "小红"]),
        (BOB, "小红", ["布丁", "照片", "公园"]),
    ]:
        text = await recall(scope)
        assert expected in text and all(x not in text for x in hidden)
    page = await person_page(engine, "", 1)
    key = next(
        x["id"]
        for x in page["people"]
        if x["sender"] == "alice"
        and x["adapter"] == "wx"
        and x["account"] == "robot"
        and x["persona"] == PERSONA
    )
    page = await person_page(engine, key, 1)
    grouped = {
        item["text"]: {s["group"] for s in item["sources"]} for item in page["items"]
    }
    assert grouped == {
        "买了一只猫": {"", "A@chatroom", "B@chatroom"},
        "布丁": {""},
        "照片": {"A@chatroom"},
        "公园": {"B@chatroom"},
    }
    assert (await person_page(engine, key, 1, "布丁"))["total"] == 1
    assert (await person_page(engine, "unknown", 1))["total"] == 0

    ids = {item["text"]: item["sources"][0]["id"] for item in page["items"]}

    async def read(scope, detail, extra=None):
        return await read_memory_evidence_core(
            memory_engine=engine,
            recall_session_id=scope,
            recall_persona_id=PERSONA,
            memory_id=ids[detail],
            include_source=True,
            extra_scopes=extra,
            verify_wechat=True,
        )

    assert (await read(ROOM, "布丁"))["status"] == "not_found"
    assert (await read(ROOM, "公园"))["status"] == "not_found"
    assert "A@chatroom" in (await read(DM, "照片", [ROOM]))["origin"]
    assert "本人私聊" in (await read(DM, "布丁"))["origin"]


@pytest.mark.asyncio
async def test_dashboard_route_and_tool_scope(real_db_stack):
    engine = real_db_stack["memory_engine"]
    await seed(engine)
    handler = real_db_stack["event_handler"]
    config = ConfigManager({})
    plugin = SimpleNamespace(
        config_manager=config,
        _ensure_plugin_ready=AsyncMock(return_value=(True, "")),
        initializer=SimpleNamespace(
            memory_engine=engine,
            conversation_manager=handler.conversation_manager,
            index_validator=None,
        ),
    )
    app = Quart(__name__)
    api = PluginPageApi(plugin)
    async with app.test_request_context(
        "/profiles/wechat",
        query_string={
            "q": "布丁",
            "person": json.dumps(
                ["wx", "robot", "alice", PERSONA], separators=(",", ":")
            ),
        },
    ):
        result = await api.wechat_people()
        assert result["status"] == "ok"
        assert [item["text"] for item in result["data"]["items"]] == ["布丁"]

    for tool_type in (MemorySearchTool, AgenticMemorySearchTool):
        tool = tool_type(
            context=handler.context, config_manager=config, memory_engine=engine
        )
        for scope in (DM, ROOM):
            wrapper = SimpleNamespace(context=SimpleNamespace(event=event(scope)))
            response = json.loads(await tool.call(wrapper, query="kitten", k=8))
            assert "error" not in response
            origins = [x["origin"] for x in response["results"]]
            assert any("A@chatroom" in o for o in origins)
            assert any("本人私聊" in o for o in origins) == (scope == DM)
            assert any("B@chatroom" in o for o in origins) == (scope == DM)
            assert all(
                x["session_id"] in (DM, ROOM, OTHER) for x in response["results"]
            )
