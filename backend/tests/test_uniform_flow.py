"""同质多件 · 统一价专端端到端：题面示例、同价边界、余额不足、撤回、改量废旧试算、
合法纠库存、重复结算只扣一次且交付齐全、主持人快照与资金对账。"""
import uuid

from app.db import SessionLocal
from app.models import Allocation, AuctionItem, Bid, SettlementAttempt, Wallet

from .test_bids_flow import _advance, _assert_ledger_consistent, _idem

INITIAL_TOTAL = 0 + 1000 + 1000 + 1000 + 500  # host + 甲乙丙丁种子余额合计


def _uniform_item(client, host, *, quantity=10, reserve_price=50,
                  duration_seconds=600, title="统一价纪念品"):
    payload = {
        "title": title,
        "description": "同质多件统一价专场（虚构）",
        "start_price": reserve_price,
        "auction_type": "UNIFORM",
        "quantity": quantity,
        "duration_seconds": duration_seconds,
        "idem_key": f"u-{uuid.uuid4().hex[:12]}",
    }
    r = client.post("/api/items", json=payload, headers=host)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["auction_type"] == "UNIFORM" and body["quantity"] == quantity
    return body


def _place_u(client, who, item_id, limit_price, quantity, version=None):
    payload = {
        "item_id": item_id, "max_price": limit_price, "quantity": quantity,
        "idem_key": _idem("ub"),
    }
    if version is not None:
        payload["expected_item_version"] = version
    return client.post("/api/bids", json=payload, headers=who)


def _update_u(client, who, bid_id, *, new_quantity=None, new_limit_price=None, version=None):
    return client.post(
        "/api/bids/update",
        json={"bid_id": bid_id, "new_quantity": new_quantity,
              "new_limit_price": new_limit_price, "idem_key": _idem("uu"),
              "expected_bid_version": version},
        headers=who,
    )


def _withdraw_u(client, who, bid_id, version):
    return client.post(
        "/api/bids/withdraw",
        json={"bid_id": bid_id, "idem_key": _idem("uw"),
              "expected_bid_version": version},
        headers=who,
    )


def _assert_money_conserved():
    """全局对账：当前总余额 + 全部扣款（统一价交付 + 经典成交）== 初始种子总额。"""
    db = SessionLocal()
    current = sum(x for (x,) in db.query(Wallet.balance).all())
    uniform_charged = sum(x for (x,) in db.query(Allocation.charged_amount).all())
    classic_charged = sum(
        x for (x,) in db.query(Bid.filled_price)
        .join(AuctionItem, AuctionItem.id == Bid.item_id)
        .filter(AuctionItem.auction_type == "CLASSIC", Bid.status == "FILLED").all()
    )
    assert current + uniform_charged + classic_charged == INITIAL_TOTAL
    # 扣了积分必有交付记录：每条 FILLED 统一价委托都有 allocated>0 的交付行
    for bid in db.query(Bid).join(AuctionItem, AuctionItem.id == Bid.item_id).filter(
        AuctionItem.auction_type == "UNIFORM", Bid.status == "FILLED"
    ).all():
        alloc = db.query(Allocation).filter(Allocation.bid_id == bid.id).one()
        assert alloc.allocated_quantity == bid.filled_quantity > 0
        assert alloc.charged_amount == bid.filled_price * bid.filled_quantity
    db.close()


def test_textbook_uniform_example_6_4_0_at_70(client, auth):
    """库存10底50：甲6限80、乙5限70、丙4限60 -> 配6/4/0、统一价70、共扣700。"""
    item = _uniform_item(client, auth.host, quantity=10, reserve_price=50)
    item_id = item["id"]

    a = _place_u(client, auth.alice, item_id, 80, 6).json()
    b = _place_u(client, auth.bob, item_id, 70, 5).json()
    c = _place_u(client, auth.carol, item_id, 60, 4).json()
    # 按量乘价冻结：甲 6*80=480、乙 5*70=350、丙 4*60=240
    assert a["frozen_amount"] == 480 and b["frozen_amount"] == 350 and c["frozen_amount"] == 240
    wa = client.get("/api/wallet", headers=auth.alice).json()
    assert wa["frozen_total"] == 480 and wa["available"] == 1000 - 480

    # 截止前试算：甲预排 6、乙预排 4、丙预排 0，预估价 70；丙看不到他人限价
    preview = client.get(f"/api/bids/preview/{item_id}", headers=auth.carol).json()
    by_bid = {r["bid_id"]: r for r in preview["ranked"]}
    assert by_bid[a["id"]]["projected_allocated"] == 6
    assert by_bid[b["id"]]["projected_allocated"] == 4
    assert by_bid[c["id"]]["projected_allocated"] == 0
    assert preview["projected_clear_price"] == 70 and preview["projected_remaining_stock"] == 0
    assert all(r["limit_price"] is None for r in preview["ranked"] if not r["is_mine"])

    _advance(client, auth.host, 700)
    detail = client.get(f"/api/items/{item_id}", headers=auth.host).json()
    assert detail["status"] == "SETTLED" and detail["sale_price"] == 70
    assert detail["remaining_quantity"] == 0

    # 钱包：甲冻480扣420、乙冻350扣280、丙240全退
    wa = client.get("/api/wallet", headers=auth.alice).json()
    wb = client.get("/api/wallet", headers=auth.bob).json()
    wc = client.get("/api/wallet", headers=auth.carol).json()
    assert wa["balance"] == 1000 - 420 and wa["frozen_total"] == 0
    assert wb["balance"] == 1000 - 280 and wb["frozen_total"] == 0
    assert wc["balance"] == 1000 and wc["frozen_total"] == 0

    # 交付清单：甲6、乙4；丙0配量不进待交；乙未配的1件绝不能出现
    deliveries = client.get("/api/wallet/all-deliveries", headers=auth.host).json()
    item_del = [d for d in deliveries if d["item_id"] == item_id]
    assert {(d["wallet_name"], d["allocated_quantity"]) for d in item_del} == {
        ("甲的钱包", 6), ("乙的钱包", 4),
    }
    assert sum(d["charged_amount"] for d in item_del) == 700
    assert all(d["allocated_quantity"] > 0 for d in item_del)

    # 成交单：两位赢家各一行，统一价 70，带数量与扣费
    trades = [t for t in client.get("/api/wallet/all-trades", headers=auth.host).json()
              if t["item_id"] == item_id]
    assert len(trades) == 2 and all(t["sale_price"] == 70 for t in trades)
    assert {t["wallet_name"]: (t["allocated_quantity"], t["charged_amount"]) for t in trades} == {
        "甲的钱包": (6, 420), "乙的钱包": (4, 280),
    }

    # 主持人完整快照揭示全部限价与配量依据
    snap = client.get(f"/api/items/{item_id}/settlement", headers=auth.host).json()
    assert snap["clear_price"] == 70 and snap["total_allocated"] == 10
    assert snap["total_charged"] == 700 and snap["remaining_quantity"] == 0
    limits = {r["wallet_name"]: r["limit_price"] for r in snap["allocations"]}
    assert limits == {"甲的钱包": 80, "乙的钱包": 70, "丙的钱包": 60}
    # 非主持人不能查完整快照
    assert client.get(f"/api/items/{item_id}/settlement", headers=auth.alice).status_code == 403

    _assert_money_conserved()
    _assert_ledger_consistent()


def test_single_bidder_undersubscribed_at_reserve_keeps_stock(client, auth):
    """只甲要6：需求不足 -> 全配、底价50、保留余货4。"""
    item = _uniform_item(client, auth.host, quantity=10, reserve_price=50)
    _place_u(client, auth.alice, item["id"], 80, 6)
    _advance(client, auth.host, 700)
    detail = client.get(f"/api/items/{item['id']}", headers=auth.host).json()
    assert detail["status"] == "SETTLED" and detail["sale_price"] == 50
    assert detail["remaining_quantity"] == 4
    wa = client.get("/api/wallet", headers=auth.alice).json()
    assert wa["balance"] == 1000 - 6 * 50  # 300
    deliveries = client.get("/api/wallet/deliveries", headers=auth.alice).json()
    one = [d for d in deliveries if d["item_id"] == item["id"]][0]
    assert one["allocated_quantity"] == 6 and one["charged_amount"] == 300
    _assert_money_conserved()


def test_equal_limit_cross_boundary_partial_last(client, auth):
    """同价跨边界：库存5，甲乙同限60各要3，序号小者先满，末人配2。"""
    item = _uniform_item(client, auth.host, quantity=5, reserve_price=50)
    a = _place_u(client, auth.alice, item["id"], 60, 3).json()
    b = _place_u(client, auth.bob, item["id"], 60, 3).json()
    assert a["accept_seq"] < b["accept_seq"]
    _advance(client, auth.host, 700)
    trades = [t for t in client.get("/api/wallet/all-trades", headers=auth.host).json()
              if t["item_id"] == item["id"]]
    got = {t["wallet_name"]: t["allocated_quantity"] for t in trades}
    assert got == {"甲的钱包": 3, "乙的钱包": 2}
    assert all(t["sale_price"] == 60 for t in trades)
    _assert_money_conserved()


def test_huge_quantity_insufficient_balance_rejected(client, auth):
    """巨大数量导致按量冻结超余额：拒绝且无冻结、无委托残留。"""
    item = _uniform_item(client, auth.host, quantity=1000, reserve_price=50)
    # 丁余额500：要100件×50=5000，远超可用
    r = _place_u(client, auth.dave, item["id"], 50, 100)
    assert r.status_code == 409
    db = SessionLocal()
    assert db.query(Bid).filter(Bid.item_id == item["id"], Bid.status == "ACTIVE").count() == 0
    db.close()
    w = client.get("/api/wallet", headers=auth.dave).json()
    assert w["frozen_total"] == 0 and w["available"] == 500


def test_quantity_over_stock_and_limit_below_reserve_rejected(client, auth):
    item = _uniform_item(client, auth.host, quantity=10, reserve_price=50)
    assert _place_u(client, auth.alice, item["id"], 50, 11).status_code == 422  # 超库存
    assert _place_u(client, auth.alice, item["id"], 49, 1).status_code == 422   # 低于底价
    # 普通单件竞拍拒收数量字段
    from .conftest import make_item
    classic = make_item(client, auth.host)
    r = client.post("/api/bids",
                    json={"item_id": classic["id"], "max_price": 120, "quantity": 2,
                          "idem_key": _idem("x")},
                    headers=auth.alice)
    assert r.status_code == 422


def test_withdraw_before_deadline_releases_and_excludes_from_clear(client, auth):
    """截止前撤回：冻结立即释放，且不参与清算（库存让给后人）。"""
    item = _uniform_item(client, auth.host, quantity=5, reserve_price=50)
    a = _place_u(client, auth.alice, item["id"], 80, 5).json()
    _place_u(client, auth.bob, item["id"], 70, 5)
    # 甲撤回：5 件冻结释放
    assert _withdraw_u(client, auth.alice, a["id"], a["version"]).status_code == 200
    wa = client.get("/api/wallet", headers=auth.alice).json()
    assert wa["frozen_total"] == 0 and wa["available"] == 1000
    _advance(client, auth.host, 700)
    # 乙独食：需求5恰满库存，按最后获配单位限价70（需求覆盖库存）
    trades = [t for t in client.get("/api/wallet/all-trades", headers=auth.host).json()
              if t["item_id"] == item["id"]]
    assert len(trades) == 1 and trades[0]["wallet_name"] == "乙的钱包"
    assert trades[0]["allocated_quantity"] == 5 and trades[0]["sale_price"] == 70
    # 撤回撞截止被拒（沿用身份/状态规则）
    db = SessionLocal()
    assert db.query(Bid).filter(Bid.id == a["id"]).one().status == "WITHDRAWN"
    db.close()
    _assert_money_conserved()


def test_update_quantity_invalidates_old_preview(client, auth):
    """改量废旧试算：试算不持久化，改量后再试算得到新结果，接受序号保留。"""
    item = _uniform_item(client, auth.host, quantity=10, reserve_price=50)
    a = _place_u(client, auth.alice, item["id"], 80, 6).json()
    seq_before = a["accept_seq"]
    p1 = client.get(f"/api/bids/preview/{item['id']}", headers=auth.alice).json()
    assert p1["my_projection"]["projected_allocated"] == 6

    # 改量 6 -> 3，接受序号不变，冻结从 480 降到 240
    r = _update_u(client, auth.alice, a["id"], new_quantity=3, version=a["version"])
    assert r.status_code == 200, r.text
    updated = r.json()
    assert updated["accept_seq"] == seq_before and updated["quantity"] == 3
    assert updated["frozen_amount"] == 240 and updated["version"] == a["version"] + 1
    p2 = client.get(f"/api/bids/preview/{item['id']}", headers=auth.alice).json()
    assert p2["my_projection"]["projected_allocated"] == 3  # 旧试算已废

    # 旧版本号改单被拒
    assert _update_u(client, auth.alice, a["id"], new_quantity=2,
                     version=a["version"]).status_code == 409
    # 改单超余额被拒且原委托不变：乙可用650，把单位限价抬到300需冻结1500、追加1150 -> 409
    bob = _place_u(client, auth.bob, item["id"], 70, 5).json()
    r = _update_u(client, auth.bob, bob["id"], new_limit_price=300, version=bob["version"])
    assert r.status_code == 409
    db = SessionLocal()
    row = db.get(Bid, bob["id"])
    assert row.max_price == 70 and row.quantity == 5 and row.frozen_amount == 350
    db.close()


def test_legal_quantity_correction_after_preview_and_withdraw(client, auth):
    """试算后合法纠库存：有生效委托时锁库存；撤光后主持人可改，新版本生效。"""
    item = _uniform_item(client, auth.host, quantity=10, reserve_price=50)
    a = _place_u(client, auth.alice, item["id"], 80, 6).json()
    client.get(f"/api/bids/preview/{item['id']}", headers=auth.alice)  # 试算不锁任何东西

    # 有有效委托时纠库存被拒
    r = client.patch(f"/api/items/{item['id']}",
                     json={"quantity": 12, "version": item["version"]},
                     headers=auth.host)
    assert r.status_code == 409
    # 撤光委托
    assert _withdraw_u(client, auth.alice, a["id"], a["version"]).status_code == 200
    r = client.patch(f"/api/items/{item['id']}",
                     json={"quantity": 12, "version": item["version"]},
                     headers=auth.host)
    assert r.status_code == 200, r.text
    assert r.json()["quantity"] == 12 and r.json()["remaining_quantity"] == 12
    # 旧页版本提交被拒
    assert client.patch(f"/api/items/{item['id']}",
                        json={"quantity": 8, "version": item["version"]},
                        headers=auth.host).status_code == 409


def test_repeated_settlement_charges_once_and_keeps_delivery_complete(client, auth):
    """重复结算：多次触发只扣一次、一个 COMMITTED 台账、交付行不翻倍、扣必有交付。"""
    item = _uniform_item(client, auth.host, quantity=10, reserve_price=50)
    _place_u(client, auth.alice, item["id"], 80, 6)
    _place_u(client, auth.bob, item["id"], 70, 5)
    _place_u(client, auth.carol, item["id"], 60, 4)
    _advance(client, auth.host, 700)

    from app import services
    db = SessionLocal()
    services.settle_due_items(db)  # 已收口，应为空操作
    services.settle_item(db, item["id"])
    db.close()
    # 再次快进并扫描，仍不得重复扣款/重复落交付
    _advance(client, auth.host, 10)
    db = SessionLocal()
    services.settle_due_items(db)
    db.close()

    wa = client.get("/api/wallet", headers=auth.alice).json()
    wb = client.get("/api/wallet", headers=auth.bob).json()
    wc = client.get("/api/wallet", headers=auth.carol).json()
    assert wa["balance"] == 1000 - 420
    assert wb["balance"] == 1000 - 280
    assert wc["balance"] == 1000  # 丙全退

    db = SessionLocal()
    committed = db.query(SettlementAttempt).filter(
        SettlementAttempt.item_id == item["id"],
        SettlementAttempt.phase == "COMMITTED",
    ).count()
    assert committed == 1  # 同品只一条成交台账
    allocs = db.query(Allocation).filter(Allocation.item_id == item["id"]).all()
    assert len(allocs) == 3  # 每个参与委托一行，不翻倍
    assert sum(a.allocated_quantity for a in allocs) == 10
    assert sum(a.charged_amount for a in allocs) == 700
    db.close()
    _assert_money_conserved()


def test_frozen_rows_carry_unit_price_and_quantity(client, auth):
    """冻结清单同时覆盖统一价（单价×数量）与经典单件（数量恒1）的响应结构。"""
    uniform = _uniform_item(client, auth.host, quantity=10, reserve_price=50)
    _place_u(client, auth.alice, uniform["id"], 80, 6)
    from .conftest import make_item
    classic = make_item(client, auth.host, start_price=100, increment=10)
    client.post("/api/bids",
                json={"item_id": classic["id"], "max_price": 120, "idem_key": _idem("fz")},
                headers=auth.alice)

    rows = client.get("/api/wallet/frozen", headers=auth.alice).json()
    by_item = {r["item_id"]: r for r in rows}
    u = by_item[uniform["id"]]
    assert u["auction_type"] == "UNIFORM" and u["unit_price"] == 80 and u["quantity"] == 6
    assert u["frozen_amount"] == 480
    k = by_item[classic["id"]]
    assert k["auction_type"] == "CLASSIC" and k["unit_price"] == 120 and k["quantity"] == 1
    assert k["frozen_amount"] == 120
    # 钱包总冻结 = 480 + 120
    w = client.get("/api/wallet", headers=auth.alice).json()
    assert w["frozen_total"] == 600 and w["available"] == 400


def test_uniform_after_deadline_rejects_withdraw_update_and_new_bid(client, auth):
    """截止先结算：统一价品截止后撤回/改单/新报一律 409，沿用既有身份与状态规则。"""
    item = _uniform_item(client, auth.host, quantity=5, reserve_price=50, duration_seconds=60)
    a = _place_u(client, auth.alice, item["id"], 80, 3).json()
    _place_u(client, auth.bob, item["id"], 70, 3)
    _advance(client, auth.host, 61)
    detail = client.get(f"/api/items/{item['id']}", headers=auth.host).json()
    assert detail["status"] == "SETTLED"

    # 取结算后的最新委托版本，确保 409 来自状态/截止规则而非旧页版本号
    fresh = next(b for b in client.get("/api/bids/mine", headers=auth.alice).json()
                 if b["id"] == a["id"])
    assert fresh["status"] == "FILLED"
    # 撤回撞截止/已结算
    r = _withdraw_u(client, auth.alice, a["id"], fresh["version"])
    assert r.status_code == 409
    # 改单撞截止/已结算
    r = _update_u(client, auth.alice, a["id"], new_quantity=1, version=fresh["version"])
    assert r.status_code == 409
    # 新报撞截止
    r = _place_u(client, auth.carol, item["id"], 60, 1)
    assert r.status_code == 409
    db = SessionLocal()
    assert db.get(Bid, a["id"]).status == "FILLED"
    db.close()


def test_uniform_no_active_bid_unsold_keeps_stock(client, auth):
    """统一价品无有效委托：流拍，余货=全库存，无扣款无交付。"""
    item = _uniform_item(client, auth.host, quantity=10, reserve_price=50)
    _advance(client, auth.host, 700)
    detail = client.get(f"/api/items/{item['id']}", headers=auth.host).json()
    assert detail["status"] == "UNSOLD" and detail["remaining_quantity"] == 10
    assert client.get("/api/wallet/all-deliveries", headers=auth.host).json() == []
    _assert_money_conserved()


def test_uniform_prepare_crash_recover_charges_once(client, auth):
    """统一价两阶段中断恢复：阶段一已提交后重入，只扣一次且交付齐全。"""
    from app import services
    from app.models import CrashPoint
    item = _uniform_item(client, auth.host, quantity=10, reserve_price=50)
    _place_u(client, auth.alice, item["id"], 80, 6)
    _place_u(client, auth.bob, item["id"], 70, 5)
    _advance(client, auth.host, 700)

    db = SessionLocal()
    row = db.get(AuctionItem, item["id"])
    row.status = "OPEN"
    row.sale_price = None
    row.remaining_quantity = 10
    db.query(Bid).filter(Bid.item_id == item["id"]).update(
        {Bid.status: "ACTIVE", Bid.filled_price: None,
         Bid.filled_quantity: None, Bid.filled_at: None}
    )
    db.query(Allocation).filter(Allocation.item_id == item["id"]).delete()
    db.query(SettlementAttempt).filter(SettlementAttempt.item_id == item["id"]).delete()
    db.query(Wallet).filter(Wallet.name.in_(["甲的钱包", "乙的钱包"])).update(
        {Wallet.balance: 1000}, synchronize_session=False
    )
    db.commit()
    db.close()

    prep_db = SessionLocal()
    attempt = services._prepare(prep_db, item["id"])
    assert attempt is not None and attempt.auction_type == "UNIFORM"
    assert attempt.total_allocated == 10 and attempt.total_charged == 700
    prep_db.close()

    # 收口阶段注入崩溃一次，再重入恢复
    cdb = SessionLocal()
    cdb.add(CrashPoint(name="settle_after_finalize", enabled=True, fired=False))
    cdb.commit()
    cdb.close()
    import pytest
    rec = SessionLocal()
    with pytest.raises(RuntimeError):
        services.settle_item(rec, item["id"])
    rec.close()
    rec2 = SessionLocal()
    view = services.settle_item(rec2, item["id"])
    rec2.close()
    assert view["status"] == "SETTLED" and view["clear_price"] == 70

    db = SessionLocal()
    alice = db.query(Wallet).filter(Wallet.name == "甲的钱包").one()
    bob = db.query(Wallet).filter(Wallet.name == "乙的钱包").one()
    assert alice.balance == 1000 - 420 and bob.balance == 1000 - 280
    # 本场景只有甲、乙两笔参与清算 -> 2 条交付行（甲6乙4），不翻倍
    assert db.query(Allocation).filter(Allocation.item_id == item["id"]).count() == 2
    assert db.query(SettlementAttempt).filter(
        SettlementAttempt.item_id == item["id"],
        SettlementAttempt.phase == "COMMITTED").count() == 1
    db.close()
    _assert_money_conserved()
