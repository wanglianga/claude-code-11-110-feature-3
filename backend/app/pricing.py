"""纯函数定价规则（无 IO，便于单测）。

排序：限价降序、接受序号升序。
- 仅一人：领先价 = 起价
- 多人：领先价 = min(最高限价, 次高限价 + 固定增幅)
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class RankedBid:
    bid_id: int
    wallet_id: int
    max_price: int
    accept_seq: int


def rank_bids(bids: Sequence[RankedBid]) -> list[RankedBid]:
    return sorted(bids, key=lambda b: (-b.max_price, b.accept_seq))


def leading_price(start_price: int, increment: int, bids: Sequence[RankedBid]) -> int | None:
    ordered = rank_bids(bids)
    if not ordered:
        return None
    if len(ordered) == 1:
        return start_price
    top, second = ordered[0], ordered[1]
    return min(top.max_price, second.max_price + increment)


def leader(bids: Sequence[RankedBid]) -> RankedBid | None:
    ordered = rank_bids(bids)
    return ordered[0] if ordered else None


# ------------------------------------------------- 同质多件 · 统一价专场
# 规则（题目口径）：
# - 拍品有整数库存 quantity 与正整数底价 reserve_price；每份委托带正整数数量 quantity
#   与不低于底价的单位限价 limit_price，受理即按 数量 × 限价 冻结。
# - 截止排序：单位限价降序、接受序号升序；先满足前人，末人可部分获配、单位不可拆。
# - 需求不少于库存：所有中标单位统一按「最后获配单位」的限价成交。
# - 需求不足库存：全部需求照配，统一按底价成交，余货保留。
# 实现保留「数量阶梯 + 累计定位边界」，不把大需求展开成逐单位行；
# 另提供 iter_uniform_units 在需要逐件审计时即时展开，两种口径同源、结果一致。
@dataclass(frozen=True)
class UniformBid:
    bid_id: int
    wallet_id: int
    limit_price: int
    quantity: int
    accept_seq: int


@dataclass(frozen=True)
class UniformAllocation:
    bid_id: int
    wallet_id: int
    accept_seq: int
    rank: int            # 0 基排序名次（限价降序、序号升序）
    limit_price: int     # 本人单位限价
    requested: int       # 原始需求
    allocated: int       # 实际获配（末人可部分，单位不可拆；0 表示落选）
    clear_price: int | None  # 中标单位统一价；落选为 None


@dataclass(frozen=True)
class UniformClearing:
    quantity_available: int
    reserve_price: int
    total_demand: int
    total_allocated: int
    remaining_stock: int
    demand_covers_stock: bool
    clear_price: int | None              # 全场中标单位同一价；无中标为 None
    boundary_bid_id: int | None          # 最后获配单位所属委托（定价依据）
    boundary_accept_seq: int | None
    allocations: list[UniformAllocation]


def rank_uniform_bids(bids: Sequence[UniformBid]) -> list[UniformBid]:
    return sorted(bids, key=lambda b: (-b.limit_price, b.accept_seq))


def clear_uniform(quantity_available: int, reserve_price: int,
                  bids: Sequence[UniformBid]) -> UniformClearing:
    """统一价清算纯函数。quantity_available/reserve_price 为正整数，bids 为有效委托。"""
    if quantity_available <= 0:
        raise ValueError("库存必须为正整数")
    if reserve_price <= 0:
        raise ValueError("底价必须为正整数")

    ordered = rank_uniform_bids(bids)
    total_demand = sum(b.quantity for b in ordered)
    demand_covers = total_demand >= quantity_available

    # 阶梯累计定位边界：逐段切量，remaining 为尚未分配库存，不展开逐单位。
    raw: list[tuple[UniformBid, int, int]] = []  # (bid, rank, allocated)
    remaining = quantity_available
    boundary_bid_id: int | None = None
    boundary_seq: int | None = None
    for rank, bid in enumerate(ordered):
        if bid.quantity <= 0 or bid.limit_price < reserve_price:
            raise ValueError("存在非法委托：数量须为正、限价不得低于底价")
        allocated = 0
        if remaining > 0:
            allocated = min(bid.quantity, remaining)
            remaining -= allocated
            boundary_bid_id = bid.bid_id       # 不断覆盖，最终留下最后获配单位所在段
            boundary_seq = bid.accept_seq
        raw.append((bid, rank, allocated))

    total_allocated = quantity_available - remaining
    if total_allocated == 0:
        clear_price: int | None = None
    elif demand_covers:
        # 需求不少于库存：定价 = 最后获配单位的限价（边界段限价）
        boundary_bid = next(b for b in ordered if b.bid_id == boundary_bid_id)
        clear_price = boundary_bid.limit_price
    else:
        # 需求不足：全配，统一底价，保留余货
        clear_price = reserve_price

    allocations = [
        UniformAllocation(
            bid_id=bid.bid_id,
            wallet_id=bid.wallet_id,
            accept_seq=bid.accept_seq,
            rank=rank,
            limit_price=bid.limit_price,
            requested=bid.quantity,
            allocated=allocated,
            clear_price=clear_price if allocated > 0 else None,
        )
        for bid, rank, allocated in raw
    ]
    return UniformClearing(
        quantity_available=quantity_available,
        reserve_price=reserve_price,
        total_demand=total_demand,
        total_allocated=total_allocated,
        remaining_stock=remaining,
        demand_covers_stock=demand_covers,
        clear_price=clear_price,
        boundary_bid_id=boundary_bid_id,
        boundary_accept_seq=boundary_seq,
        allocations=allocations,
    )


def iter_uniform_units(clearing: UniformClearing):
    """把阶梯结果即时展开为逐单位审计行（全局单位序号 1..total_allocated）。

    仅用于解释/核验，不参与落库；与阶梯切量同源，故逐件查与分段算结论一致。
    """
    unit_no = 0
    for alloc in clearing.allocations:
        for _ in range(alloc.allocated):
            unit_no += 1
            yield {
                "unit_no": unit_no,
                "bid_id": alloc.bid_id,
                "wallet_id": alloc.wallet_id,
                "accept_seq": alloc.accept_seq,
                "rank": alloc.rank,
                "limit_price": alloc.limit_price,
                "clear_price": alloc.clear_price,
            }
