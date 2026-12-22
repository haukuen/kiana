# doubili

视频解析插件。支持自动解析 B站、抖音、小红书、小黑盒链接，下载并发送视频或图片内容。

## 功能特性

- **B站解析**：支持 BV号、AV号、短链接（b23.tv）
- **抖音解析**：支持分享短链接、视频/图文作品链接
- **小红书解析**：支持笔记链接、短链接（xhslink）
- **小黑盒解析**：支持帖子分享链接（图文 / 视频）
- 自动识别链接，无需命令触发
- 支持各平台独立的分群开关控制

> **QQ 官方机器人的限制**：每条消息只能带一个媒体，也没有合并转发，所以多图的
> 抖音图文、小黑盒图文**只发第一张图**。QQ 官方不下发分享卡片（json 消息段），
> 只能识别消息里的文字链接。

## 支持的链接格式

### B站

- 完整链接：`https://www.bilibili.com/video/BV1xxxxxxxxx`
- 短链接：`https://b23.tv/xxxxxx`
- AV号：`av170001`
- BV号：`BV1xxxxxxxxx`

### 抖音

- 分享链接：`https://v.douyin.com/xxxxxx`
- 完整链接：`https://www.douyin.com/video/xxxxxx`、`/note/xxxxxx`、`/slides/xxxxxx`

### 小红书

- 笔记链接：`https://www.xiaohongshu.com/explore/xxxxx`
- 短链接：`https://xhslink.com/xxxxx`

### 小黑盒

- 分享链接：`https://api.xiaoheihe.cn/v3/bbs/app/api/web/share?...&link_id=xxxxxx`
- 网页链接：`https://www.xiaoheihe.cn/app/bbs/link/xxxxxx`

真机上小黑盒分享卡片到机器人这边是一个 text 段，`jump_url` 后面就是分享链接，不需要额外处理卡片。

## 使用示例

### B站视频

```
用户: https://www.bilibili.com/video/BV1xx411c7mD
Bot: [视频]
```

### 抖音视频

```
用户: https://v.douyin.com/iRxxxxxx/
Bot: 视频标题
Bot: [视频]
```

QQ 官方视频超过 30MB 会被降级成文件发送。抖音同一作品有多档清晰度，插件会挑
`MAX_VIDEO_SIZE` 以内最清晰的一档（优先 H.264），每档都超限时回复「视频大小超过…」。

### 抖音图文

```
用户: https://v.douyin.com/iRxxxxxx/
Bot: 作品标题
Bot: [第一张图片]
```

抖音图床只有 webp 且要带 Referer，插件会先下载、转成 JPEG 再上传。

### 小红书笔记

图文笔记发**一条 Markdown 消息**：加粗标题 + 正文前 250 字，不带图片：

```
用户: https://www.xiaohongshu.com/explore/xxxxx
Bot: **标题**
     正文前 250 字…
```

用户自己分享的小红书卡片只显示几十字摘要，机器人这条把正文多展示一些。
正文超过 250 字截断，避免长笔记刷屏。视频笔记照旧下载后发视频。

### 小黑盒图文

```
用户: [小黑盒分享卡片]
Bot: **帖子标题**
     作者: xxx

     正文前 250 字…
Bot: [第一张图片]
```

### 小黑盒视频

```
用户: [小黑盒分享卡片]
Bot: **视频标题**
     作者: xxx
Bot: [视频]
```

小黑盒视频只有一档清晰度，超过 `MAX_VIDEO_SIZE` 就像抖音一样回复「视频大小超过…」。

## 配置项

在 `.env` 或 `.env.prod` 中配置：

| 配置项 | 类型 | 默认值 | 说明 |
|--------|------|--------|------|
| `enable_bilibili` | bool | true | 是否启用B站解析 |
| `enable_douyin` | bool | true | 是否启用抖音解析 |
| `enable_xiaohongshu` | bool | true | 是否启用小红书解析 |
| `enable_heybox` | bool | true | 是否启用小黑盒解析 |
| `xiaohongshu_cookie` | str | "" | 小红书 Cookie（可选；不配也能解析，配了会随请求带上） |

### B站分群配置

| 配置项 | 类型 | 默认值 | 说明 |
|--------|------|--------|------|
| `bilibili_group_mode` | str | "all" | 群组控制模式：all/whitelist/blacklist |
| `bilibili_group_whitelist` | list | [] | 白名单群组（填群 openid） |
| `bilibili_group_blacklist` | list | [] | 黑名单群组（填群 openid） |

### 抖音分群配置

| 配置项 | 类型 | 默认值 | 说明 |
|--------|------|--------|------|
| `douyin_group_mode` | str | "all" | 群组控制模式：all/whitelist/blacklist |
| `douyin_group_whitelist` | list | [] | 白名单群组（填群 openid） |
| `douyin_group_blacklist` | list | [] | 黑名单群组（填群 openid） |

### 小红书分群配置

| 配置项 | 类型 | 默认值 | 说明 |
|--------|------|--------|------|
| `xiaohongshu_group_mode` | str | "all" | 群组控制模式：all/whitelist/blacklist |
| `xiaohongshu_group_whitelist` | list | [] | 白名单群组（填群 openid） |
| `xiaohongshu_group_blacklist` | list | [] | 黑名单群组（填群 openid） |

### 小黑盒分群配置

| 配置项 | 类型 | 默认值 | 说明 |
|--------|------|--------|------|
| `heybox_group_mode` | str | "all" | 群组控制模式：all/whitelist/blacklist |
| `heybox_group_whitelist` | list | [] | 白名单群组（填群 openid） |
| `heybox_group_blacklist` | list | [] | 黑名单群组（填群 openid） |

### 视频限制配置

| 配置项 | 类型 | 默认值 | 说明 |
|--------|------|--------|------|
| `MAX_VIDEO_SIZE` | int | 29360128 | 最大视频大小（字节），默认 28MB；QQ 视频超过 30MB 会变成文件发送，不建议调大 |
| `MAX_VIDEO_DURATION` | int | 300 | 最大视频时长（秒），默认 5 分钟 |
| `VIDEO_QUALITY` | int | 64 | B站视频清晰度参数 |

## 注意事项

- 小红书解析不依赖 Cookie：只要链接带着分享卡片里的 `xsec_token` 就能解析
- 小黑盒解析不需要登录，但接口有风控：触发腾讯验证码时接口返回 `show_captcha`，插件不重试，直接回复获取失败
- 视频大小和时长有限制，超出限制的视频不发送，只回复提示
- B站视频清晰度受限于免登录可访问的最高画质
- 部分平台可能因接口变化导致解析失败
- 私聊和群聊均支持解析
