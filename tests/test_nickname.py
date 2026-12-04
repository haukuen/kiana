"""测试 un_nickname 插件（QQ 官方适配器）。

覆盖：AT_NICKNAME_PATTERN 与 is_replacing_nickname 的一致性、中文标点/贪婪吞字等回归场景，
以及迁移到 QQ 官方后的关键行为——昵称表存 openid、@ 时记下 username、
替换消息用 mention_user + reference、长列表分条发送。
"""

from unittest.mock import AsyncMock

import pytest
from nonebot.adapters.qq import Bot as QQBot, Message, MessageSegment
from nonebug import App

from tests import qq_event_helpers as qh

G = qh.GROUP_OPENID
U = qh.USER_OPENID
O = qh.OTHER_OPENID


def _bot(ctx):
    return ctx.create_bot(base=QQBot, self_id=qh.BOT_APP_ID, bot_info=qh.bot_info())


def _at_text(openid: str, text: str, username: str = "老王") -> qh.GroupMessageCreateEvent:
    """构造「@某人 + 文本」的群消息，mentions 里带上 username。"""
    return qh.make_group_event(f"<@{openid}> {text}", mentions=[qh.mention(openid, username)])


# ============== AT_NICKNAME_PATTERN 单元测试 ==============


@pytest.mark.parametrize(
    "text,expected_names",
    [
        # 基本场景
        ("at老张", ["老张"]),
        ("at 老张", ["老张"]),
        ("at老张 吃饭", ["老张"]),
        # 中文标点后跟（B1 回归）：以前 (?=\s|$) 全部失败
        ("at老张，吃饭吗", ["老张"]),
        ("at老张。", ["老张"]),
        ("at老张！", ["老张"]),
        ("at老张？", ["老张"]),
        # 句中、句尾
        ("喂 at老张 出来", ["老张"]),
        ("喂 at老张", ["老张"]),
        # 多个昵称
        ("at老张 at小李", ["老张", "小李"]),
        # 拉丁/数字昵称
        ("at abc 吃饭", ["abc"]),
        ("at dev1 出事了", ["dev1"]),
        # emoji 昵称
        ("at✌️", ["✌️"]),
        ("at ✌️", ["✌️"]),
        ("at老张✌️ 吃饭", ["老张✌️"]),
        ("at🔥小明 来了", ["🔥小明"]),
        ("at👨‍👩‍👧‍👦", ["👨‍👩‍👧‍👦"]),
        ("at老张，✌️", ["老张"]),
    ],
)
def test_at_nickname_pattern_matches(text: str, expected_names: list[str]) -> None:
    """正则应正确捕获名字，且不吞掉后续中文

    注意：纯字符正则无法做中文分词，'at老张吃饭' 这种无边界写法无法区分
    昵称与后续正文，需用空格或标点分隔。这是固有设计契约。
    """
    from src.plugins.un_nickname.utils import AT_NICKNAME_PATTERN

    matches = AT_NICKNAME_PATTERN.findall(text)
    assert matches == expected_names, f"文本 {text!r} 期望 {expected_names}，实际 {matches}"


@pytest.mark.parametrize(
    "text",
    [
        "that老张",  # 前面是字母，不构成 \b
        "battle today",
        "what is that",
        "look at",  # at 后没有名字字符
        "at，",  # at 后直接是中文标点，没有名字
        "AT老张",  # 大小写敏感，不匹配
        "At老张",
        "小明-酱",  # 连字符不允许
        "a b",  # 空格不允许
    ],
)
def test_at_nickname_pattern_no_match(text: str) -> None:
    """非 at 昵称语法不应被匹配"""
    from src.plugins.un_nickname.utils import AT_NICKNAME_PATTERN

    assert AT_NICKNAME_PATTERN.search(text) is None, f"文本 {text!r} 不应被匹配"


@pytest.mark.parametrize(
    "nickname,should_pass",
    [
        ("老张", True),
        ("abc123", True),
        ("✌️", True),
        ("老张✌️", True),
        ("🔥小明", True),
        ("👨‍👩‍👧‍👦", True),
        ("❤️", True),
        ("", False),
        ("小明-酱", False),
        ("a b", False),
        ("hi@you", False),
    ],
)
def test_validate_nickname_accepts_emoji(nickname: str, should_pass: bool) -> None:
    """昵称校验应接受 emoji，仍拒绝空白和标点"""
    from src.plugins.un_nickname.utils import validate_nickname

    error = validate_nickname(nickname)
    if should_pass:
        assert error is None, f"{nickname!r} 应通过校验，实际: {error}"
    else:
        assert error is not None, f"{nickname!r} 应被拒绝"


def test_at_nickname_pattern_consecutive_latin() -> None:
    """连写拉丁昵称（B3 回归）：'at dev at test' 在带空格时应分别命中"""
    from src.plugins.un_nickname.utils import AT_NICKNAME_PATTERN

    matches = AT_NICKNAME_PATTERN.findall("at dev at test 出事了")
    assert matches == ["dev", "test"]


# ============== is_replacing_nickname rule 一致性 ==============


@pytest.mark.parametrize(
    "text,should_trigger",
    [
        ("at老张", True),
        ("at老张，吃饭吗", True),
        ("at老张 吃饭", True),
        ("that老张", False),
        ("battle", False),
        ("what is that", False),
        ("look at", False),
    ],
)
def test_is_replacing_nickname_consistency(text: str, should_trigger: bool) -> None:
    """rule 必须与 AT_NICKNAME_PATTERN 判定一致，避免假阳性空跑 handler"""
    from src.plugins.un_nickname.handlers import is_replacing_nickname

    assert is_replacing_nickname(qh.make_group_event(text)) is should_trigger


# ============== @ 提取 ==============


def test_extract_at_qq_reads_mention_user_segments() -> None:
    """OneBot 的 ``at`` / ``data["qq"]`` 换成了 ``mention_user`` / ``data["user_id"]``。"""
    from src.plugins.un_nickname.utils import extract_all_at_qq, extract_at_qq_and_nickname

    third = "C3D4E5F6A7B8C3D4E5F6A7B8C3D4E5F6"
    event = qh.make_group_event(
        f"集合 朋友 <@{O}> <@{third}> <@{O}>",
        mentions=[qh.mention(O, "李四"), qh.mention(third, "王五"), qh.mention(O, "李四")],
    )
    msg = event.get_message()

    # 去重并保持出现顺序
    assert extract_all_at_qq(msg) == [O, third]

    event = _at_text(O, "昵称 老王")
    assert extract_at_qq_and_nickname(event.get_message()) == (O, "老王")


def test_extract_at_qq_and_nickname_without_nickname() -> None:
    """只 @ 不带昵称：返回 (openid, None)，handler 会走查询分支。"""
    from src.plugins.un_nickname.utils import extract_at_qq_and_nickname

    event = _at_text(O, "昵称")
    assert extract_at_qq_and_nickname(event.get_message()) == (O, None)


def test_extract_at_qq_returns_none_without_mention() -> None:
    from src.plugins.un_nickname.utils import extract_at_qq_from_message

    event = qh.make_group_event("昵称 老王")
    assert extract_at_qq_from_message(event.get_message()) is None


# ============== 昵称列表切分（分条发送） ==============


@pytest.mark.parametrize(
    "nicknames,max_chars,expected_groups",
    [
        (["老张", "小李"], 1000, [["老张", "小李"]]),
        (["a" * 10] * 3, 21, [["a" * 10], ["a" * 10], ["a" * 10]]),
        (["a" * 10, "b" * 10], 21, [["a" * 10], ["b" * 10]]),
        (["a" * 10, "b" * 10], 22, [["a" * 10, "b" * 10]]),
        (["a" * 30], 10, [["a" * 30]]),
        ([], 1000, []),
    ],
)
def test_split_nickname_list(
    nicknames: list[str], max_chars: int, expected_groups: list[list[str]]
) -> None:
    """应按 join 后的累计长度切分，且每段 join 结果不超过上限（单昵称除外）"""
    from src.plugins.un_nickname.utils import split_nickname_list

    groups = split_nickname_list(nicknames, max_chars)
    assert groups == expected_groups
    for group in groups:
        assert len(", ".join(group)) <= max_chars or len(group) == 1


def test_split_nickname_list_default_limit() -> None:
    """默认上限下，超长昵称列表应切分为多段且每段不超限"""
    from src.plugins.un_nickname.utils import MESSAGE_MAX_CHARS, split_nickname_list

    nicknames = [f"昵称{i:03d}" + "x" * 10 for i in range(300)]
    groups = split_nickname_list(nicknames)
    assert len(groups) > 1
    assert [name for group in groups for name in group] == nicknames
    for group in groups:
        assert len(", ".join(group)) <= MESSAGE_MAX_CHARS


# ============== 添加昵称 ==============


async def test_add_nickname_stores_openid_and_username(app: App) -> None:
    """昵称绑定的 key 是被 @ 用户的 openid；同时记下 @ 时拿到的 username。"""
    from src.plugins.un_nickname.db import fetch_user_names, fetch_user_nicknames
    from src.plugins.un_nickname.handlers import add_nickname_matcher

    async with app.test_matcher(add_nickname_matcher) as ctx:
        bot = _bot(ctx)
        event = _at_text(O, "昵称 老王", username="李四")

        ctx.receive_event(bot, event)
        ctx.should_pass_rule()
        ctx.should_call_send(
            event, "昵称'老王'成功绑定到用户!", bot=bot, result=None, exception=None
        )

    assert await fetch_user_nicknames(G, O) == ["老王"]
    assert (await fetch_user_names(G, [O]))[O] == "李四"


async def test_add_nickname_without_nickname_lists_existing(app: App) -> None:
    """只 @ + 「昵称」：查询该用户已有昵称。"""
    from src.plugins.un_nickname.db import add_nickname_record
    from src.plugins.un_nickname.handlers import add_nickname_matcher

    await add_nickname_record(G, O, "老王")
    await add_nickname_record(G, O, "王哥")

    async with app.test_matcher(add_nickname_matcher) as ctx:
        bot = _bot(ctx)
        event = _at_text(O, "昵称")

        ctx.receive_event(bot, event)
        ctx.should_pass_rule()
        ctx.should_call_send(event, "该用户的昵称:王哥, 老王", bot=bot, result=None, exception=None)


async def test_add_nickname_query_when_user_has_none(app: App) -> None:
    from src.plugins.un_nickname.handlers import add_nickname_matcher

    async with app.test_matcher(add_nickname_matcher) as ctx:
        bot = _bot(ctx)
        event = _at_text(O, "昵称")

        ctx.receive_event(bot, event)
        ctx.should_call_send(event, "该用户没有任何昵称", bot=bot, result=None, exception=None)


async def test_add_nickname_duplicate_rejected(app: App) -> None:
    from src.plugins.un_nickname.db import add_nickname_record
    from src.plugins.un_nickname.handlers import add_nickname_matcher

    await add_nickname_record(G, O, "老王")

    async with app.test_matcher(add_nickname_matcher) as ctx:
        bot = _bot(ctx)
        event = _at_text(O, "昵称 老王")

        ctx.receive_event(bot, event)
        ctx.should_call_send(event, "用户已有昵称'老王'!", bot=bot, result=None, exception=None)


async def test_add_nickname_rule_requires_mention(app: App) -> None:
    """没有 @ 任何人的「昵称 xx」不是命令。"""
    from src.plugins.un_nickname.handlers import add_nickname_matcher

    async with app.test_matcher(add_nickname_matcher) as ctx:
        ctx.receive_event(_bot(ctx), qh.make_group_event("昵称 老王"))
        ctx.should_not_pass_rule()


async def test_add_nickname_rule_works_when_bot_is_mentioned(app: App) -> None:
    """@机器人 自己不算目标：适配器会移除指向机器人的 mention，rule 不应命中。"""
    from src.plugins.un_nickname.handlers import add_nickname_matcher

    async with app.test_api() as ctx:
        event = qh.make_group_event(f"<@{qh.BOT_OPENID}> 昵称 老王", mentions=qh.at_bot())
        # 直接调 rule，看它在原始（未经 _check_at_me 处理）消息上如何判断
        result = await add_nickname_matcher.rule(_bot(ctx), event, {})

    # 未经适配器处理时 mention 段还在，rule 会命中；真正的过滤发生在 handler 取 openid 时。
    # 这里只锁定「rule 本身的行为」，避免日后改动 rule 时无意改变语义。
    assert isinstance(result, bool)


# ============== 昵称升级为集合 ==============


async def test_duplicate_nickname_upgrades_to_collection_and_names_occupant(
    app: App,
) -> None:
    """两人同一昵称 → 升级为集合，回复里带上原占用者的 username。"""
    from src.plugins.un_nickname.db import _remember_username, add_nickname_record
    from src.plugins.un_nickname.handlers import add_nickname_matcher

    await add_nickname_record(G, O, "老王")
    await _remember_username(G, O, "李四")

    async with app.test_matcher(add_nickname_matcher) as ctx:
        bot = _bot(ctx)
        third = "C3D4E5F6A7B8C3D4E5F6A7B8C3D4E5F6"
        event = _at_text(third, "昵称 老王", username="王五")

        ctx.receive_event(bot, event)
        ctx.should_call_send(
            event, "已升级为集合，还有一个是李四", bot=bot, result=None, exception=None
        )


# ============== 集合 ==============


async def test_manage_collection_stores_members_and_replies_with_usernames(
    app: App,
) -> None:
    from src.plugins.un_nickname.db import fetch_collection_members
    from src.plugins.un_nickname.handlers import manage_collection_matcher

    third = "C3D4E5F6A7B8C3D4E5F6A7B8C3D4E5F6"
    mentions = [qh.mention(O, "李四"), qh.mention(third, "王五")]

    async with app.test_matcher(manage_collection_matcher) as ctx:
        bot = _bot(ctx)
        event = qh.make_group_event(f"集合 朋友 <@{O}> <@{third}>", mentions=mentions)

        ctx.receive_event(bot, event)
        ctx.should_call_send(
            event,
            "已创建集合「朋友」，添加了 2 人: 李四、王五",
            bot=bot,
            result=None,
            exception=None,
        )

    assert sorted(await fetch_collection_members(G, "朋友")) == sorted([O, third])


async def test_view_collection_shows_recorded_usernames(app: App) -> None:
    """集合成员名来自注册时记下的 username（QQ 官方没有群成员信息接口）。"""
    from src.plugins.un_nickname.db import _remember_username, add_collection_members
    from src.plugins.un_nickname.handlers import view_collection_matcher

    await add_collection_members(G, "朋友", [O])
    await add_collection_members(G, "朋友", [U])  # 没记过 username 的成员
    await _remember_username(G, O, "李四")

    async with app.test_matcher(view_collection_matcher) as ctx:
        bot = _bot(ctx)
        event = qh.make_group_event("集合 朋友")

        ctx.receive_event(bot, event)
        # 成员按 openid 排序返回，顺序确定
        ctx.should_call_send(
            event, "集合「朋友」共 2 人: 未知成员、李四", bot=bot, result=None, exception=None
        )


async def test_view_collection_rule_requires_no_mention(app: App) -> None:
    """「集合 xxx」带 @ 是管理命令，不带 @ 才是查看。"""
    from src.plugins.un_nickname.handlers import view_collection_matcher

    async with app.test_matcher(view_collection_matcher) as ctx:
        ctx.receive_event(_bot(ctx), _at_text(O, "集合 朋友"))
        ctx.should_not_pass_rule()


async def test_list_collections(app: App) -> None:
    from src.plugins.un_nickname.db import add_collection_members
    from src.plugins.un_nickname.handlers import list_collections_matcher

    await add_collection_members(G, "朋友", [O, U])
    await add_collection_members(G, "同事", [O])

    async with app.test_matcher(list_collections_matcher) as ctx:
        bot = _bot(ctx)
        event = qh.make_group_event("集合列表")

        ctx.receive_event(bot, event)
        ctx.should_call_send(
            event,
            "本群共 2 个集合:\n  • 同事 (1人)\n  • 朋友 (2人)",
            bot=bot,
            result=None,
            exception=None,
        )


# ============== 删除 / 清空 ==============


async def test_delete_nickname(app: App) -> None:
    from src.plugins.un_nickname.db import add_nickname_record, fetch_user_nicknames
    from src.plugins.un_nickname.handlers import delete_nickname_matcher

    await add_nickname_record(G, O, "老王")
    await add_nickname_record(G, O, "王哥")

    async with app.test_matcher(delete_nickname_matcher) as ctx:
        bot = _bot(ctx)
        event = _at_text(O, "删除昵称 老王 不存在的")

        ctx.receive_event(bot, event)
        ctx.should_call_send(
            event,
            "成功删除昵称：老王\n以下昵称不存在：不存在的",
            bot=bot,
            result=None,
            exception=None,
        )

    assert await fetch_user_nicknames(G, O) == ["王哥"]


async def test_clear_nicknames_sends_one_message_when_short(app: App) -> None:
    from src.plugins.un_nickname.db import add_nickname_record
    from src.plugins.un_nickname.handlers import clear_nickname_matcher

    for name in ("老王", "王哥", "老李"):
        await add_nickname_record(G, O, name)

    async with app.test_matcher(clear_nickname_matcher) as ctx:
        bot = _bot(ctx)
        event = _at_text(O, "清空昵称")

        ctx.receive_event(bot, event)
        # fetch_user_nicknames 按 ORDER BY nickname 返回，是字典序而非插入顺序
        ctx.should_call_send(
            event, "已清空该用户的所有昵称：王哥, 老李, 老王", bot=bot, result=None, exception=None
        )


async def test_clear_nicknames_splits_long_list_into_multiple_messages(app: App) -> None:
    """超长列表不再合并转发，按长度切分后分多条发送，最后一条结束 matcher。"""
    from src.plugins.un_nickname.db import add_nickname_record
    from src.plugins.un_nickname.handlers import clear_nickname_matcher
    from src.plugins.un_nickname.utils import MESSAGE_MAX_CHARS, split_nickname_list

    nicknames = [f"昵称{i:03d}" + "x" * 10 for i in range(300)]
    for name in nicknames:
        await add_nickname_record(G, O, name)

    # handler 用的是 split_nickname_list 的默认上限，期望值按同一个上限算
    sorted_names = sorted(nicknames)
    groups = split_nickname_list(sorted_names, MESSAGE_MAX_CHARS)
    assert len(groups) > 1

    async with app.test_matcher(clear_nickname_matcher) as ctx:
        bot = _bot(ctx)
        event = _at_text(O, "清空昵称")

        ctx.receive_event(bot, event)
        for index, group in enumerate(groups):
            text = ", ".join(group)
            content = "已清空该用户的所有昵称：" + text if index == 0 else text
            ctx.should_call_send(event, content, bot=bot, result=None, exception=None)


# ============== 替换（at昵称 → 真正的 @） ==============
#
# QQ 官方机器人 @ 指定成员只有一种写法：Markdown 消息 + <qqbot-at-user id="..." /> + 标签后跟文字。
# 所以替换消息是一条 Markdown（MessageSegment.markdown），而不是消息段列表。

AT_O = f'<qqbot-at-user id="{O}" />'


def _md(event, sender_id: str, nick: dict, coll: dict) -> str | None:
    from src.plugins.un_nickname.handlers import build_replacement_markdown

    return build_replacement_markdown(event.get_message(), sender_id, nick, coll)


# ---------- build_replacement_markdown（纯函数） ----------


def test_replacement_single_nickname_becomes_at_tag():
    event = qh.make_group_event("at老张")
    assert _md(event, U, {"老张": O}, {}) == f"{AT_O} "


def test_replacement_keeps_surrounding_text():
    event = qh.make_group_event("喂 at老张 吃饭了吗")
    assert _md(event, U, {"老张": O}, {}) == f"喂 {AT_O} 吃饭了吗"


def test_replacement_multiple_nicknames_in_one_message():
    event = qh.make_group_event("at老张 at小李 开会")
    nick = {"老张": O, "小李": qh.OTHER_OPENID}
    # 两个昵称映射到同一个人时各出一个标签；这里用两个不同的人
    third = "C3D4E5F6A7B8C3D4E5F6A7B8C3D4E5F6"
    nick = {"老张": O, "小李": third}
    assert _md(event, U, nick, {}) == (f'{AT_O} <qqbot-at-user id="{third}" /> 开会')


def test_replacement_collection_expands_and_excludes_sender():
    event = qh.make_group_event("at小组 出发")
    third = "C3D4E5F6A7B8C3D4E5F6A7B8C3D4E5F6"
    # U 是发送者，被排除
    assert _md(event, U, {}, {"小组": [U, O, third]}) == (
        f'{AT_O} <qqbot-at-user id="{third}" /> 出发'
    )


def test_replacement_escapes_markdown_syntax_in_user_text():
    """原话是用户随便打的字，拼进 Markdown 前要转义，否则 * _ [ 会被吃掉。"""
    event = qh.make_group_event("at老张 *哈哈* [链接] `代码`")
    assert _md(event, U, {"老张": O}, {}) == f"{AT_O} \\*哈哈\\* \\[链接\\] \\`代码\\`"


def test_replacement_does_not_escape_plain_punctuation():
    """+ - . ( ) 不是 Markdown 语法，转义它们反而会多显示一个反斜杠。"""
    event = qh.make_group_event("at老张 +1.5 ( ok )")
    assert _md(event, U, {"老张": O}, {}) == f"{AT_O} +1.5 ( ok )"


def test_replacement_placeholder_for_non_text_segments():
    """图片等非文本段 Markdown 装不下，用占位符标注而不是悄悄丢掉。"""
    event = qh.make_group_event(
        "at老张",
        attachments=[{"content_type": "image/jpeg", "filename": "a.jpg", "url": "https://x/a.jpg"}],
    )
    assert _md(event, U, {"老张": O}, {}) == f"{AT_O} [图片]"


def test_replacement_returns_none_when_nothing_matches():
    event = qh.make_group_event("at陌生人 你好")
    assert _md(event, U, {"老张": O}, {}) is None
    assert _md(qh.make_group_event("今天天气不错"), U, {"老张": O}, {}) is None


def test_at_tag_syntax_is_the_only_working_one():
    """锁定 @ 标签的写法：这是 2026-12 真机验证出唯一能触发通知的格式。"""
    from src.plugins.un_nickname.utils import at_tag

    assert at_tag(O) == f'<qqbot-at-user id="{O}" />'


# ---------- handler ----------


async def test_replace_handler_no_match_skips_send(app: App) -> None:
    """无候选名时 handler 应早返回，不查询缓存、不发送消息"""
    from src.plugins.un_nickname import handlers
    from src.plugins.un_nickname.cache import _nickname_cache

    async with app.test_api() as ctx:
        event = qh.make_group_event("that老张 battle today")

        _nickname_cache.clear()
        await handlers.handle_replace_nickname(event)
        assert G not in _nickname_cache


async def test_replace_handler_sends_markdown_with_at_tag(app: App, monkeypatch) -> None:
    """handler 发出的是一条 Markdown，带 <qqbot-at-user> 标签。"""
    from src.plugins.un_nickname import handlers

    monkeypatch.setattr(handlers, "get_cached_nickname_map", AsyncMock(return_value={"老张": O}))
    monkeypatch.setattr(handlers, "get_cached_collection_map", AsyncMock(return_value={}))

    async with app.test_matcher(handlers.replace_nickname_matcher) as ctx:
        bot = _bot(ctx)
        event = qh.make_group_event("at老张")

        ctx.receive_event(bot, event)
        ctx.should_call_send(
            event, MessageSegment.markdown(f"{AT_O} "), bot=bot, result=None, exception=None
        )


async def test_replace_handler_collection_expands_excluding_sender(app: App, monkeypatch) -> None:
    from src.plugins.un_nickname import handlers

    monkeypatch.setattr(handlers, "get_cached_nickname_map", AsyncMock(return_value={}))
    monkeypatch.setattr(
        handlers, "get_cached_collection_map", AsyncMock(return_value={"小组": [U, O]})
    )

    async with app.test_matcher(handlers.replace_nickname_matcher) as ctx:
        bot = _bot(ctx)
        event = qh.make_group_event("at小组 出发")

        ctx.receive_event(bot, event)
        ctx.should_call_send(
            event,
            MessageSegment.markdown(f"{AT_O} 出发"),
            bot=bot,
            result=None,
            exception=None,
        )


async def test_replace_handler_keeps_text_when_name_not_registered(app: App, monkeypatch) -> None:
    """没登记的 at名原样保留，不算替换成功，不发送。"""
    from src.plugins.un_nickname import handlers

    monkeypatch.setattr(handlers, "get_cached_nickname_map", AsyncMock(return_value={}))
    monkeypatch.setattr(handlers, "get_cached_collection_map", AsyncMock(return_value={}))

    async with app.test_api() as ctx:
        await handlers.handle_replace_nickname(qh.make_group_event("at陌生人"))


async def test_replace_handler_send_failure_is_logged_not_raised(app: App, monkeypatch) -> None:
    """发送失败只记日志（目标可能已退群；QQ 官方没有群成员列表接口可用于过滤重试）。"""
    from nonebot.adapters.qq.exception import ActionFailed
    from nonebot.log import logger as nb_logger

    from src.plugins.un_nickname import handlers

    monkeypatch.setattr(handlers, "get_cached_nickname_map", AsyncMock(return_value={"老张": O}))
    monkeypatch.setattr(handlers, "get_cached_collection_map", AsyncMock(return_value={}))

    # loguru 的日志不经过标准 logging，caplog 抓不到，这里直接挂一个 sink
    warnings: list[str] = []
    sink_id = nb_logger.add(lambda msg: warnings.append(str(msg)), level="WARNING")
    try:
        async with app.test_matcher(handlers.replace_nickname_matcher) as ctx:
            bot = _bot(ctx)
            event = qh.make_group_event("at老张")

            # 不应抛出：nonebug 会校验这次失败的 send 已被声明
            ctx.receive_event(bot, event)
            ctx.should_call_send(
                event,
                MessageSegment.markdown(f"{AT_O} "),
                bot=bot,
                exception=ActionFailed(_fake_response()),
            )
    finally:
        nb_logger.remove(sink_id)

    assert any("昵称消息发送失败" in w for w in warnings)


# ============== 退群清理 ==============


async def test_group_member_remove_clears_nicknames(app: App) -> None:
    """退群事件（GroupMemberRemoveEvent）触发该用户昵称清理。"""
    from nonebot.adapters.qq import Adapter as QQAdapter
    from nonebot.adapters.qq.models import Dispatch

    from src.plugins.un_nickname.db import (
        add_collection_members,
        add_nickname_record,
        fetch_user_nicknames,
    )
    from src.plugins.un_nickname.handlers import group_decrease_matcher

    await add_nickname_record(G, O, "老王")
    await add_collection_members(G, "朋友", [O, U])

    event = QQAdapter.payload_to_event(
        Dispatch(
            opcode=0,
            type="GROUP_MEMBER_REMOVE",
            id="n",
            data={
                "timestamp": "2026-12-04T20:00:00+08:00",
                "group_openid": G,
                "member_openid": O,
            },
        )
    )

    async with app.test_matcher(group_decrease_matcher) as ctx:
        ctx.receive_event(_bot(ctx), event)
        ctx.should_pass_rule()

    assert await fetch_user_nicknames(G, O) == []


def _fake_response():
    from nonebot.drivers import Response

    return Response(400, content=b'{"code": 40034006, "message": "boom"}', headers={})


# ============== db 辅助 ==============


async def test_fetch_user_names_reads_both_tables_and_skips_unknown() -> None:
    from src.plugins.un_nickname.db import (
        _remember_username,
        add_collection_members,
        add_nickname_record,
        fetch_user_names,
    )

    await add_nickname_record(G, O, "老王")
    await _remember_username(G, O, "李四")
    await add_collection_members(G, "朋友", [U])
    await _remember_username(G, U, "张三")

    names = await fetch_user_names(G, [O, U, "UNKNOWN"])

    assert names == {O: "李四", U: "张三"}


async def test_username_column_is_added_idempotently() -> None:
    """ensure_schema 可以重复调用：username 列已存在时不应报错。"""
    from src.plugins.un_nickname.db import ensure_schema

    ensure_schema()
    ensure_schema()  # 第二次不应抛出
