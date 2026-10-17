# us_stock（美股行情）

美股行情查询插件，支持个股、ETF 和指数。数据源为雅虎财经（通过 yfinance）。

前身为只查 QQQ 的 qqq 插件，`qqq` 触发词保留。

## 命令列表

| 命令 | 说明 |
|------|------|
| `qqq` | 查询 QQQ（纳斯达克 100 ETF）最新行情，忽略大小写（保留的旧触发词） |
| `$代码` | 查询任意美股行情，如 `$AAPL`、`$TSLA`、`$BRK.B` |
| `$代码 $代码 ...` | 批量查询，单次最多 8 个，如 `$AAPL $TSLA $NVDA` |

指数别名（官方符号以 `^` 开头无法直接输入，用别名代替）：

| 别名 | 指数 |
|------|------|
| `$SPX` / `$GSPC` | 标普 500 |
| `$DJI` | 道琼斯工业指数 |
| `$IXIC` | 纳斯达克综合指数 |
| `$VIX` | 恐慌指数 |
| `$NDX` | 纳斯达克 100 |

触发规则为整条消息匹配：`$100`、夹在句子里的 `$TSLA`（如"看看 $TSLA 吧"）、超过 5 位的代码均不会触发，避免日常聊天误触。

## 使用示例

```
用户: qqq
Bot: QQQ 732.07（+1.16%）

用户: $AAPL $TSLA
Bot: AAPL 333.63（+0.36%）
     TSLA 380.68（-1.20%）

用户: $SPX
Bot: ^GSPC 7818.93（+0.42%）
```

## 数据源说明

- 使用 [yfinance](https://github.com/ranaroussi/yfinance) 访问雅虎财经接口，底层 curl-cffi 模拟浏览器 TLS 指纹，部署环境实测可直连。
- 单标的快照首访约 1.9s，会话复用后约 0.3s；批量 8 标的约 0.7s。
- 无效代码会归入「未找到」列表，不影响同批其他代码的返回。
- 雅虎接口偶发 429 限流，失败时提示用户稍后重试即可。

## 配置项

在 `.env` 或 `.env.prod` 中配置：

| 配置项 | 类型 | 默认值 | 说明 |
|--------|------|--------|------|
| `us_stock_plugin_enabled` | bool | true | 是否启用美股行情查询插件 |
| `us_stock_enable_price_query` | bool | true | 是否启用行情查询功能 |
| `us_stock_group_mode` | str | "all" | 群组控制模式：all/whitelist/blacklist |
| `us_stock_group_whitelist` | list | [] | 白名单群组 |
| `us_stock_group_blacklist` | list | [] | 黑名单群组 |
| `us_stock_cooldown_time` | int | 10 | 群聊查询冷却时间（秒），私聊无冷却 |
