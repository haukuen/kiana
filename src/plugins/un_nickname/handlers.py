import re

from nonebot import get_plugin_config, logger, on_message, on_notice
from nonebot.adapters.qq import (
    GroupMemberRemoveEvent,
    Message,
    MessageSegment,
    QQMessageEvent,
)
from nonebot.matcher import Matcher

from ..qq_helpers import get_group_id, get_mention_names, get_user_id
from .cache import get_cached_collection_map, get_cached_nickname_map
from .config import Config
from .db import (
    _add_to_existing_collection,
    _remember_username,
    add_collection_members,
    add_nickname_record,
    clear_user_nicknames,
    delete_collection,
    delete_nicknames_from_data,
    fetch_all_collections_summary,
    fetch_collection_members,
    fetch_user_names,
    fetch_user_nicknames,
    name_exists_as_collection,
    name_exists_as_nickname,
    nickname_occupied,
    remove_collection_members,
    remove_user_from_all_collections,
    upgrade_nickname_to_collection,
)
from .utils import (
    AT_NICKNAME_PATTERN,
    at_tag,
    build_delete_reply,
    escape_markdown,
    extract_all_at_qq,
    extract_at_qq_and_nickname,
    extract_at_qq_from_message,
    parse_collection_name_from_command,
    parse_delete_command,
    split_nickname_list,
    validate_collection_name,
    validate_nickname,
)

config: Config = get_plugin_config(Config)


# ============== Rule 函数 ==============


def _text_of(event: QQMessageEvent) -> str:
    return event.get_plaintext().strip()


def _has_at(event: QQMessageEvent) -> bool:
    return any(seg.type == "mention_user" for seg in event.get_message())


def is_adding_nickname(event: QQMessageEvent) -> bool:
    """检查是否为添加昵称命令"""
    text = _text_of(event)
    return _has_at(event) and text.startswith("昵称")


def is_replacing_nickname(event: QQMessageEvent) -> bool:
    """检查消息是否包含 'at昵称' 触发语法"""
    return bool(AT_NICKNAME_PATTERN.search(event.get_plaintext()))


def is_deleting_nickname(event: QQMessageEvent) -> bool:
    """检查是否为删除昵称命令"""
    return _text_of(event).startswith(("删除昵称", "移除昵称")) and _has_at(event)


def is_clearing_nickname(event: QQMessageEvent) -> bool:
    """检查是否为清空昵称命令"""
    return _text_of(event).startswith(("清空昵称", "清除昵称")) and _has_at(event)


def is_group_decrease_event(event: GroupMemberRemoveEvent) -> bool:
    """检查是否为群成员退群事件"""
    return isinstance(event, GroupMemberRemoveEvent)


def is_managing_collection(event: QQMessageEvent) -> bool:
    """检查是否为集合管理命令: 集合 xxx @人"""
    return _text_of(event).startswith("集合 ") and _has_at(event)


def is_viewing_collection(event: QQMessageEvent) -> bool:
    """检查是否为查看集合命令: 集合 xxx (无@)"""
    text = _text_of(event)
    return text.startswith("集合 ") and not _has_at(event) and text != "集合列表"


def is_listing_collections(event: QQMessageEvent) -> bool:
    """检查是否为列出集合命令"""
    return _text_of(event) == "集合列表"


def is_removing_from_collection(event: QQMessageEvent) -> bool:
    """检查是否为移除集合成员命令"""
    return _text_of(event).startswith("移除集合 ") and _has_at(event)


def is_deleting_collection(event: QQMessageEvent) -> bool:
    """检查是否为删除集合命令"""
    return _text_of(event).startswith("删除集合 ")


# ============== Matchers ==============

add_nickname_matcher = on_message(rule=is_adding_nickname, priority=5, block=True)
# block=False：替换失败或没命中昵称时不拦截，让同一句里的其他命令（如果有）继续匹配
replace_nickname_matcher = on_message(rule=is_replacing_nickname, priority=10, block=False)
delete_nickname_matcher = on_message(rule=is_deleting_nickname, priority=5, block=True)
clear_nickname_matcher = on_message(rule=is_clearing_nickname, priority=5, block=True)
group_decrease_matcher = on_notice(rule=is_group_decrease_event, priority=50, block=False)
manage_collection_matcher = on_message(rule=is_managing_collection, priority=5, block=True)
view_collection_matcher = on_message(rule=is_viewing_collection, priority=5, block=True)
list_collections_matcher = on_message(rule=is_listing_collections, priority=5, block=True)
remove_from_collection_matcher = on_message(
    rule=is_removing_from_collection, priority=5, block=True
)
delete_collection_matcher = on_message(rule=is_deleting_collection, priority=5, block=True)


# ============== Handlers ==============


async def _send_split(matcher: type[Matcher], nicknames: list[str], prefix: str) -> None:
    """发送昵称列表：短的一条发完；长的按长度切分，前几条用 send、最后一条用 finish 结束 matcher。"""
    text = ", ".join(nicknames)
    if len(text) <= 200:
        await matcher.finish(f"{prefix}{text}")
        return

    # QQ 官方没有合并转发，按长度切分后逐条发送
    groups = split_nickname_list(nicknames)
    for index, group in enumerate(groups):
        segment_text = ", ".join(group)
        is_last = index == len(groups) - 1
        content = prefix + segment_text if index == 0 else segment_text
        if is_last:
            await matcher.finish(content)
        else:
            await matcher.send(content)


async def _remember_mentioned_names(
    group_id: str, event: QQMessageEvent, user_ids: list[str]
) -> None:
    """把 @ 时拿到的用户名记到库里（QQ 官方没有群成员信息接口，名字只能这时候拿）。"""
    mention_names = get_mention_names(event)
    for uid in user_ids:
        await _remember_username(group_id, uid, mention_names.get(uid))


@add_nickname_matcher.handle()
async def handle_add_nickname(event: QQMessageEvent) -> None:
    msg = event.get_message()
    at_qq, nickname = extract_at_qq_and_nickname(msg)

    if not at_qq:
        return

    group_id = get_group_id(event)
    if group_id is None:
        return

    if not nickname:
        existing = await fetch_user_nicknames(group_id, at_qq)
        if existing:
            await _send_split(add_nickname_matcher, existing, "该用户的昵称:")
        else:
            await add_nickname_matcher.finish("该用户没有任何昵称")
        return

    error_msg = validate_nickname(nickname)
    if error_msg:
        await add_nickname_matcher.finish(error_msg)
        return

    if await name_exists_as_collection(group_id, nickname):
        success, message = await _add_to_existing_collection(group_id, nickname, at_qq)
        await _remember_mentioned_names(group_id, event, [at_qq])
        await add_nickname_matcher.finish(message)
        return

    occupied_user_id = await nickname_occupied(group_id, nickname, at_qq)
    if occupied_user_id:
        success, error_msg = await upgrade_nickname_to_collection(
            group_id, nickname, at_qq, occupied_user_id
        )
        if success:
            await _remember_mentioned_names(group_id, event, [at_qq])
            names = await fetch_user_names(group_id, [occupied_user_id])
            occupied_user_name = names.get(occupied_user_id)
            msg_text = (
                f"已升级为集合，还有一个是{occupied_user_name}"
                if occupied_user_name
                else "已升级为集合"
            )
            await add_nickname_matcher.finish(msg_text)
        else:
            await add_nickname_matcher.finish(error_msg)
        return

    if await add_nickname_record(group_id, at_qq, nickname):
        await _remember_mentioned_names(group_id, event, [at_qq])
        await add_nickname_matcher.finish(f"昵称'{nickname}'成功绑定到用户!")
    else:
        await add_nickname_matcher.finish(f"用户已有昵称'{nickname}'!")


@delete_nickname_matcher.handle()
async def handle_delete_nickname(event: QQMessageEvent) -> None:
    msg = event.get_message()
    text = _text_of(event)

    at_qq = extract_at_qq_from_message(msg)
    if not at_qq:
        await delete_nickname_matcher.finish("请@要删除昵称的用户")
        return

    group_id = get_group_id(event)
    if group_id is None:
        return

    nicknames = parse_delete_command(text)
    if not nicknames:
        await delete_nickname_matcher.finish("请指定要删除的昵称")
        return

    user_nicknames = await fetch_user_nicknames(group_id, at_qq)
    if not user_nicknames:
        await delete_nickname_matcher.finish("该用户没有任何昵称")
        return

    success, not_found = await delete_nicknames_from_data(group_id, at_qq, nicknames)

    reply_msg = build_delete_reply(success, not_found)
    await delete_nickname_matcher.finish(reply_msg)


@clear_nickname_matcher.handle()
async def handle_clear_nickname(event: QQMessageEvent) -> None:
    at_qq = extract_at_qq_from_message(event.get_message())
    if not at_qq:
        await clear_nickname_matcher.finish("请@要清空昵称的用户")
        return

    group_id = get_group_id(event)
    if group_id is None:
        return

    cleared_nicknames = await clear_user_nicknames(group_id, at_qq)
    if not cleared_nicknames:
        await clear_nickname_matcher.finish("该用户没有任何昵称")
        return

    await _send_split(clear_nickname_matcher, cleared_nicknames, "已清空该用户的所有昵称：")


# ============== at昵称 → 真正的 @ ==============
#
# QQ 官方机器人 @ 指定成员只有一种写法（2026-12 真机验证，主动/被动回复都能触发通知）：
# 必须是 Markdown 消息（msg_type=2），用 <qqbot-at-user id="member_openid" />，标签后跟文字。
# 所以替换消息不再是「消息段列表」而是一条 Markdown；原话里的 Markdown 语法字符要转义。


def _resolve_at_targets(
    name: str,
    sender_id: str,
    nickname_to_qq: dict[str, str],
    collection_to_users: dict[str, list[str]],
) -> list[str]:
    """解析 at 目标的 openid 列表；未找到返回空列表。

    单个昵称就 @ 那一个人；集合 @ 除发送者自己以外的所有成员。
    """
    openid = nickname_to_qq.get(name)
    if openid:
        return [openid]

    members = collection_to_users.get(name)
    if members:
        return [uid for uid in members if uid != sender_id]

    return []


def _collect_text_matches(message: Message) -> dict[str, list[re.Match[str]]]:
    """收集消息里所有 at 名的匹配，按所在 text 段的原文分组。"""
    matches_by_text: dict[str, list[re.Match[str]]] = {}
    for seg in message:
        if seg.type != "text":
            continue
        text = seg.data["text"]
        if text not in matches_by_text:
            matches = list(AT_NICKNAME_PATTERN.finditer(text))
            if matches:
                matches_by_text[text] = matches
    return matches_by_text


def build_replacement_markdown(
    message: Message,
    sender_id: str,
    nickname_to_qq: dict[str, str],
    collection_to_users: dict[str, list[str]],
) -> str | None:
    """把消息里的 ``at昵称`` 换成 @ 标签，返回一条 Markdown；没有任何替换时返回 None。

    按原话的顺序直接拼接，不用分隔符：切出来的片段本身带着原来的空格
    （``喂 at老张 吃饭`` → ``"喂 "`` / 标签 / ``" 吃饭"``），再加分隔符会出现双空格。
    原话是用户随便打的字，拼进 Markdown 前要转义语法字符（:func:`escape_markdown`）。
    非文本段（图片等）Markdown 装不下，用占位符标注，避免悄悄丢内容。
    """
    parts: list[str] = []
    replaced = False

    for seg in message:
        if seg.type != "text":
            parts.append("[图片]" if seg.type == "image" else f"[{seg.type}]")
            continue

        text = seg.data["text"]
        last_pos = 0
        for match in AT_NICKNAME_PATTERN.finditer(text):
            targets = _resolve_at_targets(
                match.group(1), sender_id, nickname_to_qq, collection_to_users
            )
            if not targets:
                continue
            if match.start() > last_pos:
                parts.append(escape_markdown(text[last_pos : match.start()]))
            # 同一个名字展开成多个标签（集合）时，标签之间要用空格隔开，连在一起会解析失败
            parts.append(" ".join(at_tag(uid) for uid in targets))
            last_pos = match.end()
            replaced = True
        if last_pos < len(text):
            parts.append(escape_markdown(text[last_pos:]))

    if not replaced:
        return None

    markdown = "".join(parts)
    # @ 标签后面必须跟着内容，否则不生效：标签在末尾、或紧挨着 [图片] 这类占位符时补一个空格
    if markdown.endswith("/>") or "/>[" in markdown:
        markdown = markdown.replace("/>[", "/> [")
        if markdown.endswith("/>"):
            markdown += " "
    return markdown


@replace_nickname_matcher.handle()
async def handle_replace_nickname(event: QQMessageEvent) -> None:
    """处理昵称替换，将 'at昵称' 替换为真正的 @"""
    # 先看有没有 at 名，没有就不碰数据库
    if not _collect_text_matches(event.get_message()):
        return

    group_id = get_group_id(event)
    if group_id is None:
        return
    sender_id = get_user_id(event) or ""

    try:
        nickname_to_qq = await get_cached_nickname_map(group_id)
        collection_to_users = await get_cached_collection_map(group_id)
    except Exception as error:
        logger.warning(f"读取群 {group_id} 昵称数据失败，跳过替换: {error}")
        return

    markdown = build_replacement_markdown(
        event.get_message(), sender_id, nickname_to_qq, collection_to_users
    )
    if markdown is None:
        return

    try:
        await replace_nickname_matcher.send(MessageSegment.markdown(markdown))
    except Exception as error:
        # 只记日志不重试：目标可能已退群，QQ 官方没有群成员列表接口可用于过滤
        logger.warning(f"群 {group_id} 昵称消息发送失败: {error}")


@group_decrease_matcher.handle()
async def handle_group_decrease(event: GroupMemberRemoveEvent) -> None:
    """监听群成员退群事件，自动清理该用户的昵称"""
    group_id = event.group_openid
    user_id = event.member_openid

    cleared_nicknames = await clear_user_nicknames(group_id, user_id)
    if cleared_nicknames:
        logger.info(
            f"用户 {user_id} 退出群 {group_id}，已自动清理其昵称: {', '.join(cleared_nicknames)}"
        )

    deleted_collections = await remove_user_from_all_collections(group_id, user_id)
    if deleted_collections:
        logger.info(
            f"用户 {user_id} 退出群 {group_id}，已从集合中移除，"
            f"以下空集合已自动删除: {', '.join(deleted_collections)}"
        )


@manage_collection_matcher.handle()
async def handle_manage_collection(event: QQMessageEvent) -> None:
    text = _text_of(event)
    collection_name = parse_collection_name_from_command(text, "集合 ")

    if not collection_name:
        await manage_collection_matcher.finish("请指定集合名")
        return

    error_msg = validate_collection_name(collection_name)
    if error_msg:
        await manage_collection_matcher.finish(error_msg)
        return

    group_id = get_group_id(event)
    if group_id is None:
        return

    user_ids = extract_all_at_qq(event.get_message())
    if not user_ids:
        await manage_collection_matcher.finish("请@要添加到集合的成员")
        return

    if await name_exists_as_nickname(group_id, collection_name):
        await manage_collection_matcher.finish(f"名称「{collection_name}」已被昵称占用!")
        return

    existing_members = await fetch_collection_members(group_id, collection_name)
    is_new_collection = len(existing_members) == 0
    max_members = config.max_collection_members

    existing_set = set(existing_members)
    new_user_count = sum(1 for uid in user_ids if uid not in existing_set)

    if len(existing_members) + new_user_count > max_members:
        await manage_collection_matcher.finish(f"集合成员数超过上限（最多{max_members}人）")
        return

    added, already_exists = await add_collection_members(group_id, collection_name, user_ids)

    if not added:
        await manage_collection_matcher.finish(f"这些成员已在集合「{collection_name}」中")
        return

    # 插入之后再记名：记名是 UPDATE，行还不存在时命中不到
    await _remember_mentioned_names(group_id, event, user_ids)

    member_names = await fetch_user_names(group_id, added)
    names_str = "、".join(member_names.get(uid, "未知成员") for uid in added)

    if is_new_collection:
        reply = f"已创建集合「{collection_name}」，添加了 {len(added)} 人: {names_str}"
    else:
        reply = f"已向集合「{collection_name}」添加 {len(added)} 人: {names_str}"

    if already_exists:
        reply += f"\n（{len(already_exists)} 人已在集合中）"

    await manage_collection_matcher.finish(reply)


@view_collection_matcher.handle()
async def handle_view_collection(event: QQMessageEvent) -> None:
    text = _text_of(event)
    collection_name = parse_collection_name_from_command(text, "集合 ")

    if not collection_name:
        await view_collection_matcher.finish("请指定集合名")
        return

    group_id = get_group_id(event)
    if group_id is None:
        return

    members = await fetch_collection_members(group_id, collection_name)

    if not members:
        await view_collection_matcher.finish(f"集合「{collection_name}」不存在")
        return

    member_names = await fetch_user_names(group_id, members)
    names_str = "、".join(member_names.get(uid, "未知成员") for uid in members)
    await view_collection_matcher.finish(
        f"集合「{collection_name}」共 {len(members)} 人: {names_str}"
    )


@list_collections_matcher.handle()
async def handle_list_collections(event: QQMessageEvent) -> None:
    group_id = get_group_id(event)
    if group_id is None:
        return

    collections = await fetch_all_collections_summary(group_id)

    if not collections:
        await list_collections_matcher.finish("本群暂无集合")
        return

    lines = [f"本群共 {len(collections)} 个集合:"]
    for name, count in collections:
        lines.append(f"  • {name} ({count}人)")

    await list_collections_matcher.finish("\n".join(lines))


@remove_from_collection_matcher.handle()
async def handle_remove_from_collection(event: QQMessageEvent) -> None:
    text = _text_of(event)
    collection_name = parse_collection_name_from_command(text, "移除集合 ")

    if not collection_name:
        await remove_from_collection_matcher.finish("请指定集合名")
        return

    group_id = get_group_id(event)
    if group_id is None:
        return

    user_ids = extract_all_at_qq(event.get_message())
    if not user_ids:
        await remove_from_collection_matcher.finish("请@要移除的成员")
        return

    existing_members = await fetch_collection_members(group_id, collection_name)
    if not existing_members:
        await remove_from_collection_matcher.finish(f"集合「{collection_name}」不存在")
        return

    removed, not_found, collection_deleted = await remove_collection_members(
        group_id, collection_name, user_ids
    )

    if removed:
        member_names = await fetch_user_names(group_id, removed)
        names_str = "、".join(member_names.get(uid, "未知成员") for uid in removed)
        reply = f"已从集合「{collection_name}」移除: {names_str}"
        if collection_deleted:
            reply += f"\n集合「{collection_name}」已无成员，已自动删除"
        if not_found:
            reply += f"\n（{len(not_found)} 人不在集合中）"
        await remove_from_collection_matcher.finish(reply)
    else:
        await remove_from_collection_matcher.finish("这些成员不在集合中")


@delete_collection_matcher.handle()
async def handle_delete_collection(event: QQMessageEvent) -> None:
    text = _text_of(event)
    collection_name = parse_collection_name_from_command(text, "删除集合 ")

    if not collection_name:
        await delete_collection_matcher.finish("请指定集合名")
        return

    group_id = get_group_id(event)
    if group_id is None:
        return

    deleted_members = await delete_collection(group_id, collection_name)

    if deleted_members:
        await delete_collection_matcher.finish(
            f"已删除集合「{collection_name}」（原有 {len(deleted_members)} 人）"
        )
    else:
        await delete_collection_matcher.finish(f"集合「{collection_name}」不存在")
