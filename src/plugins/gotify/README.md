# gotify

将 Gotify 自托管推送服务的消息实时转发到 QQ。通过 WebSocket 长连接订阅 Gotify 消息流，收到消息后自动转发给配置的 QQ 用户或群组。

> **QQ 官方机器人的限制**：转发用的是**主动消息**接口（`send_to_c2c` / `send_to_group`）。
> 主动消息有频率限制（群聊约 20 条/分钟），且受 QQ 开放平台对主动推送的权限与额度约束，
> 超限或无权限时发送会失败，只记录日志、不重试。目标只能填 **openid**，填 QQ 号、群号无效。

## 功能特性

- WebSocket 长连接实时接收 Gotify 消息
- 支持同时转发到多个 QQ 用户和群组
- 断线自动重连，指数退避
- 启动时自动校验配置，缺少必要配置不启动
- `gotify列表` 命令查询所有应用信息（仅超级用户）

## 消息格式

```
📨 Gotify 通知
标题: xxx
消息内容
```

若消息无标题则只显示消息内容。

## 配置项

在 `.env` 或 `.env.prod` 中配置：

| 配置项 | 类型 | 默认值 | 说明 |
|--------|------|--------|------|
| `gotify_plugin_enabled` | bool | false | 是否启用 Gotify 转发插件 |
| `gotify_url` | str | "" | Gotify 服务器地址，如 `https://gotify.example.com` |
| `gotify_client_token` | str | "" | Gotify **Client** Token（用于接收消息） |
| `gotify_forward_users` | list | [] | **默认**转发目标用户 openid 列表 |
| `gotify_forward_groups` | list | [] | **默认**转发目标群 openid 列表 |
| `gotify_app_rules` | list | [] | 按 appid 配置的转发规则 |
| `gotify_reconnect_interval` | int | 5 | 基础重连间隔（秒），实际会指数退避 |

### 配置示例

openid 是 32 位十六进制字符串。没有查询接口，只能从机器人日志里拿：让目标用户私聊机器人一句话，
日志里 `from <user_openid>` 就是用户 openid；在目标群里发一句话，`[Group:<group_openid>]` 就是群 openid。
同一个人在私聊和群聊里的 openid 是同一个（真机实测），从群消息日志里拿到的也能用于私聊转发。

#### 示例 1：使用默认转发

```env
gotify_plugin_enabled=true
gotify_url=https://gotify.example.com
gotify_client_token=Cxxxxxxxxxx
gotify_forward_users=["<用户openid>"]
gotify_forward_groups=["<群openid>"]
```

#### 示例 2：按 appid 配置转发规则

```env
gotify_plugin_enabled=true
gotify_url=https://gotify.example.com
gotify_client_token=Cxxxxxxxxxx
gotify_app_rules=[
  {"app_id": "1", "forward_users": ["<用户openid>"], "forward_groups": []},
  {"app_id": "2", "forward_users": [], "forward_groups": ["<群openid>"]},
  {"app_id": "3", "forward_users": ["<用户openid A>", "<用户openid B>"], "forward_groups": ["<群openid B>"]}
]
```

#### 示例 3：混合使用（默认 + 按 appid）

```env
gotify_plugin_enabled=true
gotify_url=https://gotify.example.com
gotify_client_token=Cxxxxxxxxxx
gotify_forward_users=["<用户openid>"]  # 默认转发目标
gotify_forward_groups=["<群openid>"]
gotify_app_rules=[
  {"app_id": "1", "forward_users": ["<用户openid C>"], "forward_groups": []}  # appid=1 的专用规则
]
```

> **注意**：
> - `gotify_client_token` 必须是 **Client Token**（CLIENTS 页面），不是 Application Token。
> - `gotify_app_rules` 优先级高于默认转发目标。
> - 如果某个 appid 没有匹配的规则，且配置了默认转发目标，则使用默认目标。
> - 如果既没有匹配规则也没有默认目标，消息将被丢弃（记录 debug 日志）。

## 命令

### `gotify列表`

查询 Gotify 服务器上的所有应用（id、名称、描述、最后活跃时间）。仅超级用户（`.env` 中 `SUPERUSERS`）可使用。

输出示例：

```
[Gotify 应用列表]
[1] MAA
    描述: (无)
    最后活跃: 2026-04-21 18:14
[2] SRC
    描述: (无)
    最后活跃: 从未活跃
```
