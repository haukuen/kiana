from pydantic import BaseModel, Field


class Config(BaseModel):
    max_nickname_length: int = Field(default=15, description="最大昵称长度")
    max_collection_name_length: int = Field(default=15, description="集合名最大长度")
    max_collection_members: int = Field(default=50, description="单个集合最大成员数")
    cache_ttl: int = Field(default=300, description="缓存有效期（秒）")
    empty_cache_ttl: int = Field(default=30, description="空结果缓存有效期（秒）")
