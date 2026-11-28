"""请求/响应协议。行情投影刻意不含他人限价字段。"""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


# ---------------- 认证 ----------------
class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    wallet_id: int
    name: str
    is_host: bool


# ---------------- 时钟 ----------------
class ClockOut(BaseModel):
    now_virtual: datetime
    paused: bool
    rate: float


class ClockAdvanceIn(BaseModel):
    seconds: int = Field(gt=0, le=60 * 60 * 24)


class ClockPauseIn(BaseModel):
    paused: bool


# ---------------- 拍品（主持台） ----------------
class ItemCreateIn(BaseModel):
    title: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=512)
    start_price: int = Field(gt=0)
    # CLASSIC 必填固定增幅；UNIFORM 可省略（不参与统一价定价，服务端置占位 1）
    increment: int | None = Field(default=None, gt=0)
    # CLASSIC（默认单件增价）/ UNIFORM（同质多件统一价专场）
    auction_type: str = Field(default="CLASSIC", pattern="^(CLASSIC|UNIFORM)$")
    # 仅 UNIFORM：整数库存
    quantity: int | None = Field(default=None, gt=0)
    # 相对当前虚拟时间的秒数
    duration_seconds: int = Field(gt=0, le=60 * 60 * 24 * 7)
    idem_key: str = Field(min_length=8, max_length=64)


class ItemUpdateIn(BaseModel):
    title: str | None = Field(default=None, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    start_price: int | None = Field(default=None, gt=0)
    increment: int | None = Field(default=None, gt=0)
    # 仅 UNIFORM：试算后合法纠库存（无有效委托时方可调整）
    quantity: int | None = Field(default=None, gt=0)
    deadline: datetime | None = None
    version: int  # 乐观锁：旧页提交会被拒绝


class BidView(BaseModel):
    """行情中的委托视图：绝不携带 max_price（本人除外，见 service 投影）。"""

    bid_id: int
    wallet_id: int
    wallet_name: str
    accept_seq: int
    status: str
    is_mine: bool
    quantity: int = 1
    max_price: int | None = None  # 仅本人可见


class AllocationView(BaseModel):
    """交付清单/试算行：竞拍人视角下他人 limit_price 为 None。"""

    allocation_id: int | None = None
    bid_id: int
    wallet_id: int
    wallet_name: str
    accept_seq: int
    rank: int
    requested_quantity: int
    allocated_quantity: int
    clear_price: int | None = None
    charged_amount: int = 0
    is_mine: bool = False
    limit_price: int | None = None


class ItemOut(BaseModel):
    id: int
    title: str
    description: str
    auction_type: str
    start_price: int
    increment: int
    quantity: int | None = None
    remaining_quantity: int | None = None
    reserve_price: int | None = None      # 仅 UNIFORM
    total_demand: int | None = None       # 仅 UNIFORM
    deadline: datetime
    status: str
    version: int
    leading_price: int | None
    leader_wallet_id: int | None
    leader_name: str | None
    active_bid_count: int
    winner_wallet_id: int | None = None
    winner_name: str | None = None
    sale_price: int | None = None
    settled_at: datetime | None = None
    bids: list[BidView] = Field(default_factory=list)
    allocations: list[AllocationView] = Field(default_factory=list)


# ---------------- 委托 ----------------
class BidPlaceIn(BaseModel):
    item_id: int
    max_price: int = Field(gt=0)
    # 仅 UNIFORM：正整数需求数量；CLASSIC 不传或传 1
    quantity: int | None = Field(default=None, gt=0)
    idem_key: str = Field(min_length=8, max_length=64)
    # 旧页防护：提交时携带的拍品版本，过期则拒绝（None 表示不校验）
    expected_item_version: int | None = None


class BidRaiseIn(BaseModel):
    bid_id: int
    new_max_price: int = Field(gt=0)
    idem_key: str = Field(min_length=8, max_length=64)
    expected_bid_version: int  # 旧页防护


class BidUpdateIn(BaseModel):
    """统一价专场改单：数量与单位限价至少给一个，保留接受序号、重算冻结。"""

    bid_id: int
    new_quantity: int | None = Field(default=None, gt=0)
    new_limit_price: int | None = Field(default=None, gt=0)
    idem_key: str = Field(min_length=8, max_length=64)
    expected_bid_version: int


class BidWithdrawIn(BaseModel):
    bid_id: int
    idem_key: str = Field(min_length=8, max_length=64)
    expected_bid_version: int


class BidOut(BaseModel):
    id: int
    item_id: int
    wallet_id: int
    max_price: int
    quantity: int
    accept_seq: int
    status: str
    frozen_amount: int
    version: int
    filled_price: int | None = None
    filled_quantity: int | None = None
    filled_at: datetime | None = None


# ---------------- 统一价试算 / 结算快照 ----------------
class PreviewRow(BaseModel):
    bid_id: int
    wallet_id: int
    wallet_name: str
    accept_seq: int
    rank: int
    requested_quantity: int
    projected_allocated: int
    projected_clear_price: int | None
    is_mine: bool
    limit_price: int | None = None  # 试算仅本人可见


class MyProjection(BaseModel):
    bid_id: int
    requested_quantity: int
    projected_allocated: int
    projected_clear_price: int | None
    limit_price: int | None = None


class UniformPreviewOut(BaseModel):
    item_id: int
    status: str
    quantity: int
    reserve_price: int
    total_demand: int
    demand_covers_stock: bool
    projected_clear_price: int | None
    projected_remaining_stock: int
    boundary_bid_id: int | None
    boundary_accept_seq: int | None
    my_projection: MyProjection | None = None
    ranked: list[PreviewRow] = Field(default_factory=list)


class SettlementSnapshotOut(BaseModel):
    item_id: int
    item_title: str
    auction_type: str
    status: str
    settlement_attempt_id: int
    phase: str
    clear_price: int | None
    sale_price: int | None
    total_demand: int | None
    total_allocated: int | None
    remaining_quantity: int | None
    total_charged: int | None
    note: str
    allocations: list[AllocationView] = Field(default_factory=list)


# ---------------- 钱包 ----------------
class WalletOut(BaseModel):
    id: int
    name: str
    balance: int
    frozen_total: int
    available: int
    is_host: bool


class FrozenRow(BaseModel):
    item_id: int
    item_title: str
    auction_type: str
    bid_id: int
    unit_price: int
    quantity: int
    frozen_amount: int
    accept_seq: int
    status: str


class DeliveryRow(BaseModel):
    item_id: int
    item_title: str
    auction_type: str
    bid_id: int
    wallet_id: int
    wallet_name: str
    allocated_quantity: int
    clear_price: int
    charged_amount: int
    accept_seq: int


# ---------------- 成交单 ----------------
class TradeOut(BaseModel):
    item_id: int
    item_title: str
    auction_type: str
    bid_id: int
    wallet_id: int
    wallet_name: str
    # 成交单位价：CLASSIC 即唯一成交价（数量恒 1）；UNIFORM 为全场统一价
    sale_price: int
    allocated_quantity: int          # CLASSIC 恒 1；UNIFORM 为实际获配件数
    charged_amount: int              # = sale_price × allocated_quantity
    filled_at: datetime
    settlement_attempt_id: int
