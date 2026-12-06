# web_config：配置管理页

浏览器访问 `http://<bot 地址>/web_config`，按插件分组编辑配置。修改写入覆盖层
`data/override.env`，**重启 bot 后生效**。

## 配置从哪来

`bot.py` 按顺序加载三层 env 文件，后面的覆盖前面的（见 `src/env_layers.py`）：

| 层 | 文件 | 谁写 | 进 git |
|---|---|---|---|
| 基础配置 | `.env.prod` | 仓库里是模板；线上 compose 挂载真实文件 | 模板进 |
| 本地 | `.env` | 手写，放本机配置与密钥 | 否 |
| 管理页覆盖 | `data/override.env` | 只由本页面写 | 否 |

进程环境变量优先于所有文件。页面上每个字段左侧的色带标出它当前来自哪一层，
「删除覆盖」即从覆盖层去掉这一项、恢复下层的值。

## 能改什么

只有插件在 `__plugin_meta__.config` 里声明过的字段，外加核心配置的 `SUPERUSERS`、`NICKNAME`。
`DRIVER`、`HOST`、`QQ_BOTS` 等不能在页面上改。

保存时的校验：把候选覆盖层写到临时文件，**按 NoneBot 启动时的方式重放加载**，所有受影响的插件
都能加载、且读回的值与提交的一致才写入。所以越界值、类型不对的值、会让插件启动失败的值都存不进去。
同名配置项被多个插件共用时（如 `download_timeout`），要同时满足每个插件的约束。

## 密钥

字段标了 `json_schema_extra={"secret": True}`（包括 `ai_providers` 里每项的 `api_key`）就只写不读：
接口返回 `__secret__:<位置>` 占位符，不会把明文发给浏览器。页面上只能「更换」或清空。

## 访问控制

| 配置 | 结果 |
|---|---|
| 设置了 `web_config_token` | 必须带 `Authorization: Bearer <token>`，页面上输入一次，存在当前标签页 |
| 未设置，`HOST=127.0.0.1` | 直接可用 |
| 未设置，`HOST=0.0.0.0`（Docker） | 拒绝一切请求 |

不按请求来源 IP 判断「本机」：Docker 端口映射进来的源 IP 是网关地址，同机反向代理转发的源 IP
又总是 127.0.0.1，按来源判断不可靠。口令比较是常数时间的。

## openid 名录

QQ 官方只给 openid，拿不到群名和群成员。机器人收到群消息、私聊、按钮点击时，把群 openid 和
发送者 openid、昵称记进 SQLite（`web_config_directory` 表，同一个 openid 一分钟最多写一次）。
群可以在页面上写备注；编辑白名单等 openid 字段时从名录里选，也可以直接粘贴。

## Docker 部署

```yaml
volumes:
  - ./data:/app/data          # 覆盖层 data/override.env 和 SQLite 都在这里
  - ./.env.prod:/app/.env.prod
```

容器里 `HOST=0.0.0.0`，所以必须在挂载的 `.env.prod` 里设置 `web_config_token`，否则管理页不可用。
镜像不包含 `.env`（`.dockerignore` 已排除）。

## 前端

`static/` 下是不需要构建的单页：`index.html` + `app.js` + `app.css`。Vue 3.5.47 与
Element Plus 2.14.9 放在 `static/vendor/`（固定版本、离线可用，校验和见 `SHA256SUMS`，许可证均为 MIT）。
升级时用 `npm pack` 取官方包里的 `dist` 文件替换，并更新文件名与 `SHA256SUMS`。

## 接口

前缀 `/web_config/api`，除 `/meta` 外都要鉴权。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/meta` | `{"auth": "token" \| "loopback" \| "disabled"}` |
| GET | `/state` | 层、插件、字段描述、生效值（密钥已占位）、来源、是否待重启 |
| PATCH | `/config` | `{"set": {...}, "unset": [...]}`；校验失败返回 422 与逐项原因 |
| GET | `/directory` | 名录 `{"group": [...], "user": [...]}` |
| PUT | `/directory/{group\|user}/{openid}` | 设置备注 `{"note": "..."}` |
| DELETE | `/directory/{group\|user}/{openid}` | 删除一条记录 |
