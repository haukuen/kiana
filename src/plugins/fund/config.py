from typing import Literal

from pydantic import BaseModel, Field


class Config(BaseModel):
    """Fund 插件配置类

    遵循 NoneBot2 插件配置标准，支持环境变量和配置文件
    """

    # 插件开关
    fund_plugin_enabled: bool = Field(default=True, description="是否启用基金查询插件")

    # 分群配置
    fund_group_mode: Literal["all", "whitelist", "blacklist"] = Field(
        default="all",
        description="群组控制模式: all(全部群启用) | whitelist(仅白名单群) | blacklist(黑名单外的群)",
    )
    fund_group_whitelist: list[str] = Field(
        default=[], description="白名单群组(仅在 whitelist 模式生效)"
    )
    fund_group_blacklist: list[str] = Field(
        default=[], description="黑名单群组(仅在 blacklist 模式生效)"
    )

    # 显示配置
    fund_display_recent_days: int = Field(default=5, ge=1, le=30, description="显示最近天数")

    # 功能开关
    fund_enable_etf: bool = Field(default=True, description="是否启用ETF查询")
    fund_enable_lof: bool = Field(default=True, description="是否启用LOF查询")
    fund_enable_stocks: bool = Field(default=True, description="是否启用股票查询")
    fund_enable_off_market: bool = Field(default=True, description="是否启用场外基金查询")
    fund_enable_index: bool = Field(default=True, description="是否启用指数查询")
    # 场外基金的十大重仓股。默认关闭：QQ 官方没有折叠/合并转发，带上这 10 行回复太长。
    # 关闭时连持仓接口都不请求。想恢复在 .env 里设 fund_enable_holdings=true。
    fund_enable_holdings: bool = Field(default=False, description="是否在基金回复里附带十大重仓股")
    # 不附带时，在场外基金回复下挂一个「十大重仓股」按钮，点了才查、才发。
    # 需要 QQ_BOTS 的 intent 里打开 interaction，否则按钮点了没反应。
    fund_holdings_button: bool = Field(
        default=True, description="十大重仓股不附带时，是否在场外基金回复下挂查看按钮"
    )

    # 指数定时播报：中午闭市、下午闭市各推一次。休市日（报价时间不是今天）不发。
    fund_enable_broadcast: bool = Field(default=False, description="是否启用指数定时播报")
    fund_broadcast_codes: list[str] = Field(
        default=["000001.SH"], description="播报的指数代码", max_length=5
    )
    fund_broadcast_noon_time: str = Field(
        default="11:35", description="午间播报时间（HH:MM，北京时间），留空则不播"
    )
    fund_broadcast_close_time: str = Field(
        default="15:05", description="收盘播报时间（HH:MM，北京时间），留空则不播"
    )
    fund_broadcast_groups: list[str] = Field(
        default=[],
        description="播报目标群 openid 列表",
        json_schema_extra={"openid": "group"},
    )
    fund_broadcast_users: list[str] = Field(
        default=[],
        description="播报目标用户 openid 列表（私聊）",
        json_schema_extra={"openid": "user"},
    )
