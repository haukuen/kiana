"""web_config 插件自身配置。"""

from pydantic import BaseModel, Field


class Config(BaseModel):
    web_config_token: str = Field(
        default="",
        description="管理页访问口令；留空时只在 HOST 为回环地址（127.0.0.1）时可用",
        json_schema_extra={"secret": True},
    )
