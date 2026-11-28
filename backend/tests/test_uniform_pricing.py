"""统一价专场清算纯函数：覆盖题目口径与边界（同价次序、末人部分、不足额保余货）。"""
import pytest

from app.pricing import UniformBid, clear_uniform, iter_uniform_units, rank_uniform_bids


def _u(bid_id, limit, qty, seq, wallet=None):
    return UniformBid(
        bid_id=bid_id,
        wallet_id=wallet if wallet is not None else bid_id,
        limit_price=limit,
        quantity=qty,
        accept_seq=seq,
    )


def _map(clearing):
    return {a.bid_id: a for a in clearing.allocations}


def test_textbook_example_6_4_0_at_70():
    """库存10底50：甲6限80、乙5限70、丙4限60 -> 配6/4/0，统一价70。"""
    bids = [_u(1, 80, 6, 1), _u(2, 70, 5, 2), _u(3, 60, 4, 3)]
    c = clear_uniform(10, 50, bids)

    assert c.total_demand == 15 and c.demand_covers_stock is True
    assert c.total_allocated == 10 and c.remaining_stock == 0
    assert c.clear_price == 70  # 最后获配单位在乙段，取乙限价
    assert c.boundary_bid_id == 2 and c.boundary_accept_seq == 2

    m = _map(c)
    assert (m[1].allocated, m[1].clear_price) == (6, 70)
    assert (m[2].allocated, m[2].clear_price) == (4, 70)  # 末人部分获配
    assert (m[3].allocated, m[3].clear_price) == (0, None)  # 丙落选，不进交付清单口径

    # 资金口径：甲 6*70=420、乙 4*70=280，共 700；乙未配的 1 件不计任何交付
    charged = sum(a.allocated * a.clear_price for a in c.allocations if a.allocated)
    assert charged == 700
    assert sum(a.allocated for a in c.allocations) == 10


def test_single_bidder_undersubscribed_uses_reserve_and_keeps_stock():
    """只甲要6：需求不足 -> 全配、用底价50、保留余货4。"""
    c = clear_uniform(10, 50, [_u(1, 80, 6, 1)])
    assert c.demand_covers_stock is False
    assert c.total_allocated == 6 and c.remaining_stock == 4
    assert c.clear_price == 50
    m = _map(c)
    assert (m[1].allocated, m[1].clear_price) == (6, 50)


def test_equal_limit_cross_boundary_orders_by_accept_seq():
    """同价跨边界：库存5，甲乙同限60各要3，序号小者先满足，末人部分获配。"""
    bids = [_u(2, 60, 3, 2, wallet=20), _u(1, 60, 3, 1, wallet=10)]
    c = clear_uniform(5, 50, bids)
    ordered = rank_uniform_bids(bids)
    assert [b.bid_id for b in ordered] == [1, 2]  # 同价按接受序号升序

    m = _map(c)
    assert m[1].allocated == 3 and m[2].allocated == 2
    assert c.clear_price == 60 and c.boundary_bid_id == 2
    # 两中标人统一同价
    assert {a.clear_price for a in c.allocations if a.allocated} == {60}


def test_boundary_exactly_fills_a_bid_no_partial():
    """边界恰好把某段切满（无部分获配）：库存6，3/3/3 限80/70/60。"""
    c = clear_uniform(6, 50, [_u(1, 80, 3, 1), _u(2, 70, 3, 2), _u(3, 60, 3, 3)])
    m = _map(c)
    assert (m[1].allocated, m[2].allocated, m[3].allocated) == (3, 3, 0)
    assert c.clear_price == 70 and c.boundary_bid_id == 2
    assert c.remaining_stock == 0


def test_undersubscribed_everyone_fills_at_reserve():
    """总需求小于库存：人人全配、统一底价、余货保留。"""
    c = clear_uniform(10, 50, [_u(1, 80, 2, 1), _u(2, 60, 3, 2)])
    m = _map(c)
    assert m[1].allocated == 2 and m[2].allocated == 3
    assert c.total_allocated == 5 and c.remaining_stock == 5
    assert c.clear_price == 50 and c.demand_covers_stock is False


def test_no_bid_keeps_all_stock_no_price():
    c = clear_uniform(10, 50, [])
    assert c.total_demand == 0 and c.total_allocated == 0
    assert c.remaining_stock == 10 and c.clear_price is None
    assert c.boundary_bid_id is None and c.allocations == []


def test_unit_expansion_matches_ladder():
    """逐单位展开的件数、归属与统一价必须与阶梯结果一致。"""
    bids = [_u(1, 80, 6, 1), _u(2, 70, 5, 2), _u(3, 60, 4, 3)]
    c = clear_uniform(10, 50, bids)
    units = list(iter_uniform_units(c))
    assert len(units) == c.total_allocated == 10
    assert [u["unit_no"] for u in units] == list(range(1, 11))
    # 前 6 件归甲、后 4 件归乙，丙无单位；每件统一价 70
    assert sum(1 for u in units if u["bid_id"] == 1) == 6
    assert sum(1 for u in units if u["bid_id"] == 2) == 4
    assert sum(1 for u in units if u["bid_id"] == 3) == 0
    assert {u["clear_price"] for u in units} == {70}


def test_invalid_arguments_raise():
    with pytest.raises(ValueError):
        clear_uniform(0, 50, [_u(1, 80, 1, 1)])
    with pytest.raises(ValueError):
        clear_uniform(10, 0, [_u(1, 80, 1, 1)])
    with pytest.raises(ValueError):
        clear_uniform(10, 50, [_u(1, 40, 1, 1)])  # 限价低于底价
    with pytest.raises(ValueError):
        clear_uniform(10, 50, [_u(1, 80, 0, 1)])  # 非正数量
