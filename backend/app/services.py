"""领域服务：委托受理、资金冻结、定价投影、截止结算与崩溃恢复。

并发策略（题目允许的第二种）：对拍品与钱包按统一锁序在同事务内提交——
固定加锁顺序为「拍品行 → 该品委托行 → 钱包行（按 id 升序）」，
钱包永远是最后获取的锁，因此不会形成等待环；拿锁冲突时重试并配合幂等键去重。
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from . import clock as clock_svc
from . import debug_hooks
from .config import get_settings
from .errors import DomainError
from .models import (
    Allocation,
    AuctionItem,
    Bid,
    CrashPoint,
    IdempotencyRecord,
    SettlementAttempt,
    Wallet,
)
from .pricing import (
    RankedBid,
    UniformBid,
    leading_price,
    rank_bids,
    clear_uniform,
)

logger = logging.getLogger("auction")

# 事务可重试的 PostgreSQL 状态码
RETRYABLE_SQLSTATES = {"55P03", "40001", "40P01"}  # lock_timeout / serialization / deadlock


# ---------------------------------------------------------------- 基础工具
def _set_local_lock_timeout(db: Session) -> None:
    ms = int(get_settings().lock_timeout_ms)
    db.execute(text(f"SET LOCAL lock_timeout = '{ms}ms'"))


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _hash_payload(scope: str, payload: dict) -> str:
    raw = scope + "|" + json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def _next_accept_seq(db: Session) -> int:
    return int(db.execute(text("SELECT nextval('accept_seq_seq')")).scalar_one())


def _frozen_total(db: Session, wallet_id: int) -> int:
    return int(
        db.execute(
            text(
                "SELECT COALESCE(SUM(frozen_amount),0) FROM bids "
                "WHERE wallet_id = :w AND status = 'ACTIVE'"
            ),
            {"w": wallet_id},
        ).scalar_one()
    )


def _lock_item(db: Session, item_id: int) -> AuctionItem:
    item = (
        db.query(AuctionItem)
        .filter(AuctionItem.id == item_id)
        .with_for_update()
        .one_or_none()
    )
    if item is None:
        raise DomainError(404, "拍品不存在")
    return item


def _lock_wallet(db: Session, wallet_id: int) -> Wallet:
    wallet = (
        db.query(Wallet).filter(Wallet.id == wallet_id).with_for_update().one_or_none()
    )
    if wallet is None:
        raise DomainError(404, "钱包不存在")
    return wallet


def _assert_open_and_in_time(db: Session, item: AuctionItem) -> datetime:
    now_v = clock_svc.now(db)
    if item.status != "OPEN":
        raise DomainError(409, f"拍品已结束（{item.status}），不再接受委托")
    if now_v >= item.deadline:
        raise DomainError(409, "已过截止时间，委托被拒绝（系统先行结算）")
    return now_v


# ---------------------------------------------------------------- 幂等运行器
def replay_idempotent(db: Session, idem_key: str) -> IdempotencyRecord | None:
    return (
        db.query(IdempotencyRecord)
        .filter(IdempotencyRecord.idem_key == idem_key)
        .one_or_none()
    )


def run_transaction(db: Session, work, *, retries: int = 6, sleep_s: float = 0.02):
    """统一事务入口：提交、冲突重试。work 内禁止自行 commit。"""
    last_error: Exception | None = None
    for attempt in range(retries):
        try:
            _set_local_lock_timeout(db)
            result = work(db)
            db.commit()
            return result
        except DomainError:
            db.rollback()
            raise
        except OperationalError as exc:
            db.rollback()
            sqlstate = getattr(exc.orig, "sqlstate", None)
            last_error = exc
            if sqlstate in RETRYABLE_SQLSTATES and attempt < retries - 1:
                logger.warning("事务冲突(sqlstate=%s)，第 %d 次重试", sqlstate, attempt + 1)
                import time

                time.sleep(sleep_s * (attempt + 1))
                continue
            raise DomainError(409, "系统繁忙请重试（锁冲突超时）") from exc
        except IntegrityError as exc:
            db.rollback()
            last_error = exc
            if attempt < retries - 1:
                import time

                time.sleep(sleep_s * (attempt + 1))
                continue
            raise
        except Exception:
            db.rollback()
            raise
    raise last_error  # type: ignore[misc]


def run_idempotent(db: Session, scope: str, idem_key: str, payload: dict, work):
    """重复请求返回首次结果；同键不同载荷判冲突。

    work(db) 返回 (status_code, response_dict)。
    """
    request_hash = _hash_payload(scope, payload)
    existing = replay_idempotent(db, idem_key)
    if existing is not None:
        if existing.request_hash != request_hash:
            raise DomainError(409, "幂等键已用于不同请求")
        return existing.status_code, json.loads(existing.response_json), True

    def _txn(session: Session):
        # 并发同键：唯一约束兜底，触发重试后走回放分支
        record = replay_idempotent(session, idem_key)
        if record is not None:
            if record.request_hash != request_hash:
                raise DomainError(409, "幂等键已用于不同请求")
            return record.status_code, json.loads(record.response_json), True
        status_code, response = work(session)
        session.add(
            IdempotencyRecord(
                idem_key=idem_key,
                scope=scope,
                request_hash=request_hash,
                status_code=status_code,
                response_json=json.dumps(response, ensure_ascii=False, default=str),
            )
        )
        return status_code, response, False

    try:
        return run_transaction(db, _txn)
    except DomainError:
        # 并发同键：后到事务可能在幂等登记前先撞业务冲突（如唯一有效委托），
        # 此时首个事务大概率已提交，回查并回放其结果，保证重复请求得到同一应答。
        db.rollback()
        record = replay_idempotent(db, idem_key)
        if record is not None and record.request_hash == request_hash:
            return record.status_code, json.loads(record.response_json), True
        raise


# ---------------------------------------------------------------- 崩溃注入
def crash_hook(db: Session, name: str) -> None:
    settings = get_settings()
    if not settings.debug:
        return
    point = db.query(CrashPoint).filter(CrashPoint.name == name).one_or_none()
    if point is not None and point.enabled and debug_hooks.fire_once(name):
        raise RuntimeError(f"注入崩溃点: {name}")


def pause_hook(name: str) -> None:
    """提交前停滞点（不持锁语义由调用点保证：仍在事务内、行锁已持有）。"""
    if get_settings().debug:
        debug_hooks.wait_if_paused(name)


# ---------------------------------------------------------------- 委托受理
def _is_uniform(item: AuctionItem) -> bool:
    return item.auction_type == "UNIFORM"


def place_bid(db: Session, wallet_id: int, item_id: int, max_price: int,
              expected_item_version: int | None, idem_key: str,
              quantity: int | None = None) -> dict:
    item = _lock_item(db, item_id)  # 锁序 1：拍品
    _assert_open_and_in_time(db, item)
    if expected_item_version is not None and expected_item_version != item.version:
        raise DomainError(409, "拍品资料已更新，请刷新页面后再提交（旧页提交被拒）")
    if max_price < item.start_price:
        floor_label = "底价" if _is_uniform(item) else "起价"
        raise DomainError(422, f"单位限价低于{floor_label} {item.start_price}，已拒绝")

    # 数量口径：CLASSIC 恒为单件；UNIFORM 必须给正整数数量且不超过库存
    if _is_uniform(item):
        qty = quantity or 0
        if qty <= 0:
            raise DomainError(422, "统一价专场必须提交正整数需求数量")
        if item.quantity is not None and qty > item.quantity:
            raise DomainError(422, f"需求数量 {qty} 超过库存 {item.quantity}")
    else:
        if quantity not in (None, 1):
            raise DomainError(422, "单件竞拍不接受数量字段，每件拍品一人一份")
        qty = 1

    duplicate = (
        db.query(Bid)
        .filter(Bid.item_id == item_id, Bid.wallet_id == wallet_id, Bid.status == "ACTIVE")
        .one_or_none()
    )
    if duplicate is not None:
        raise DomainError(409, "已有一份有效委托，请改单（提价/改量）或先撤回")

    need_frozen = max_price * qty
    wallet = _lock_wallet(db, wallet_id)  # 锁序 2：钱包（永远最后加锁）
    frozen = _frozen_total(db, wallet_id)
    available = wallet.balance - frozen
    if need_frozen > available:
        raise DomainError(
            409,
            f"可用积分不足：需要冻结 {need_frozen}（限价 {max_price} × 数量 {qty}），"
            f"当前可用 {available}（跨品总冻结不得超过钱包）",
        )

    seq = _next_accept_seq(db)
    bid = Bid(
        item_id=item_id,
        wallet_id=wallet_id,
        max_price=max_price,
        quantity=qty,
        accept_seq=seq,
        status="ACTIVE",
        frozen_amount=need_frozen,
        idem_key=idem_key,
    )
    db.add(bid)
    db.flush()
    pause_hook("bid_before_commit")
    crash_hook(db, "bid_before_commit")
    return _bid_dict(bid)


def _lock_bid_in_item_order(db: Session, bid_id: int,
                            wallet_id: int) -> tuple[AuctionItem, Bid]:
    """统一锁序：先拍品，再该品委托行；并在此处做身份复核。"""
    peek = db.get(Bid, bid_id)
    if peek is None:
        raise DomainError(404, "委托不存在")
    if peek.wallet_id != wallet_id:
        raise DomainError(403, "只能操作本人委托")
    item = _lock_item(db, peek.item_id)  # 锁序 1：拍品
    bid = db.query(Bid).filter(Bid.id == bid_id).with_for_update().one()  # 锁序 2：委托行
    return item, bid


def raise_bid(db: Session, wallet_id: int, bid_id: int, new_max_price: int,
              expected_bid_version: int) -> dict:
    item, old = _lock_bid_in_item_order(db, bid_id, wallet_id)
    # 锁内复核版本，杜绝并发提价互相覆盖与旧页提交
    if expected_bid_version != old.version:
        raise DomainError(409, "委托已变更，请刷新页面后再提交（旧页提交被拒）")
    if old.status != "ACTIVE":
        raise DomainError(409, f"委托当前状态 {old.status}，不可提价")
    _assert_open_and_in_time(db, item)
    if _is_uniform(item):
        raise DomainError(422, "统一价专场请使用改单接口调整数量或单位限价")
    if new_max_price <= old.max_price:
        raise DomainError(422, f"提价必须高于原限价 {old.max_price}")

    wallet = _lock_wallet(db, wallet_id)  # 锁序 3：钱包
    frozen = _frozen_total(db, wallet_id)  # 含本原委托的旧冻结
    available = wallet.balance - frozen
    new_frozen = new_max_price * old.quantity
    delta = new_frozen - old.frozen_amount
    if delta > available:
        raise DomainError(
            409,
            f"可用积分不足：追加冻结需 {delta}，当前可用 {available}",
        )

    old.max_price = new_max_price
    old.frozen_amount = new_frozen
    old.version += 1
    # 接受序号保持不变（提价保留接受序号）
    db.flush()
    return _bid_dict(old)


def update_bid(db: Session, wallet_id: int, bid_id: int,
               new_quantity: int | None, new_limit_price: int | None,
               expected_bid_version: int) -> dict:
    """统一价专场改单：调整数量和/或单位限价，保留接受序号，重算冻结。

    改量废旧试算：任何改单都以最新 ACTIVE 委托重新计算冻结与余额，旧试算不影响结果。
    """
    item, old = _lock_bid_in_item_order(db, bid_id, wallet_id)
    if expected_bid_version != old.version:
        raise DomainError(409, "委托已变更，请刷新页面后再提交（旧页提交被拒）")
    if old.status != "ACTIVE":
        raise DomainError(409, f"委托当前状态 {old.status}，不可改单")
    _assert_open_and_in_time(db, item)
    if not _is_uniform(item):
        raise DomainError(422, "单件竞拍请使用提价接口")

    qty = new_quantity if new_quantity is not None else old.quantity
    limit = new_limit_price if new_limit_price is not None else old.max_price
    if qty <= 0:
        raise DomainError(422, "需求数量必须为正整数")
    if item.quantity is not None and qty > item.quantity:
        raise DomainError(422, f"需求数量 {qty} 超过库存 {item.quantity}")
    if limit < item.start_price:
        raise DomainError(422, f"单位限价低于底价 {item.start_price}，已拒绝")
    if qty == old.quantity and limit == old.max_price:
        raise DomainError(422, "数量与限价均未变化，无需改单")

    new_frozen = limit * qty
    wallet = _lock_wallet(db, wallet_id)  # 钱包最后加锁
    frozen = _frozen_total(db, wallet_id)  # 含本委托旧冻结
    available = wallet.balance - frozen
    delta = new_frozen - old.frozen_amount
    if delta > available:
        raise DomainError(
            409,
            f"可用积分不足：改单需追加冻结 {delta}（新冻结 {new_frozen} − 旧冻结 "
            f"{old.frozen_amount}），当前可用 {available}",
        )

    old.quantity = qty
    old.max_price = limit
    old.frozen_amount = new_frozen
    old.version += 1
    # 接受序号保持不变：改单不重新排队
    db.flush()
    return _bid_dict(old)


def withdraw_bid(db: Session, wallet_id: int, bid_id: int,
                 expected_bid_version: int) -> dict:
    item, old = _lock_bid_in_item_order(db, bid_id, wallet_id)
    if expected_bid_version != old.version:
        raise DomainError(409, "委托已变更，请刷新页面后再提交（旧页提交被拒）")
    if old.status != "ACTIVE":
        raise DomainError(409, f"委托当前状态 {old.status}，无需撤回")
    _assert_open_and_in_time(db, item)  # 撤回撞截止 -> 拒绝并交由结算
    old.status = "WITHDRAWN"
    old.version += 1
    db.flush()
    # 释放即时生效：可用积分只统计 ACTIVE 冻结
    return _bid_dict(old)


# ---------------------------------------------------------------- 拍品
def create_item(db: Session, payload: dict) -> dict:
    now_v = clock_svc.now(db)
    auction_type = payload.get("auction_type", "CLASSIC")
    is_uniform = auction_type == "UNIFORM"
    if is_uniform:
        quantity = payload.get("quantity") or 0
        if quantity <= 0:
            raise DomainError(422, "统一价专场必须设置正整数库存")
        # 统一价不使用固定增幅，落一个占位正值满足约束；start_price 即单位底价
        increment = payload.get("increment") or 1
    else:
        quantity = None
        increment = payload.get("increment")
        if not increment or increment <= 0:
            raise DomainError(422, "单件竞拍必须设置正整数固定增幅")
    item = AuctionItem(
        title=payload["title"],
        description=payload.get("description", ""),
        start_price=payload["start_price"],
        increment=increment,
        auction_type="UNIFORM" if is_uniform else "CLASSIC",
        quantity=quantity,
        remaining_quantity=quantity if is_uniform else None,
        deadline=now_v + timedelta(seconds=payload["duration_seconds"]),
        status="OPEN",
        version=1,
    )
    db.add(item)
    db.flush()
    return item_dict(db, item, viewer_wallet_id=None)


def update_item(db: Session, item_id: int, payload: dict) -> dict:
    item = _lock_item(db, item_id)
    if item.status != "OPEN":
        raise DomainError(409, "拍品已结束，不可修改")
    if payload.get("version") != item.version:
        raise DomainError(409, "拍品资料已更新，请刷新主持台（旧页提交被拒）")
    price_fields = {"start_price", "increment", "deadline"}
    changing_price = any(payload.get(k) is not None for k in price_fields)
    # 统一价「试算后合法纠库存」：允许主持人在无有效委托时调整库存（quantity），
    # 一旦存在有效委托，价格/截止/库存均锁定，避免废单与冻结口径漂移。
    changing_quantity = payload.get("quantity") is not None
    if (changing_price or changing_quantity):
        active_count = (
            db.query(Bid)
            .filter(Bid.item_id == item_id, Bid.status == "ACTIVE")
            .count()
        )
        if active_count > 0:
            raise DomainError(409, "已有有效委托时不可调整起价/底价/增幅/截止/库存")
    for field in ("title", "description", "start_price", "increment", "deadline"):
        value = payload.get(field)
        if value is not None:
            setattr(item, field, value)
    if changing_quantity:
        new_qty = payload["quantity"]
        if not _is_uniform(item):
            raise DomainError(422, "单件竞拍不支持库存字段")
        if new_qty <= 0:
            raise DomainError(422, "库存必须为正整数")
        item.quantity = new_qty
        item.remaining_quantity = new_qty
    item.version += 1
    db.flush()
    return item_dict(db, item, viewer_wallet_id=None)


# ---------------------------------------------------------------- 结算（可恢复两阶段）
def settle_due_items(db: Session) -> list[dict]:
    """扫描所有到期拍品：先结算再拒新报的服务端保证。"""
    now_v = clock_svc.now(db)
    due = (
        db.query(AuctionItem)
        .filter(AuctionItem.status.in_(["OPEN", "SETTLING"]), AuctionItem.deadline <= now_v)
        .order_by(AuctionItem.id)
        .all()
    )
    results = []
    for item in due:
        results.append(settle_item(db, item.id))
    return [r for r in results if r is not None]


def settle_item(db: Session, item_id: int) -> dict | None:
    """结算入口，自动区分「准备」与「中断恢复」。

    阶段一（独立事务 PREPARED）：锁拍品 → 定价 → 标记输赢 → 赢家扣款一次。
    阶段二（独立事务 COMMITTED）：拍品置终态、回写成交信息。
    任一点崩溃都可重入：PREPARED 已持久化则只做阶段二，绝不重复扣款。
    """
    # 阶段二：恢复或正常收尾
    finishing = _try_finalize(db, item_id)
    if finishing is not None:
        return finishing

    # 阶段一：准备
    prepared = _prepare(db, item_id)
    if prepared is None:
        return None  # 未到期

    # 阶段一提交后立刻做阶段二（同一请求内）；若进程在此刻崩溃，
    # 下次 sweep/请求凭 PREPARED 台账走 _try_finalize 恢复。
    return _try_finalize(db, item_id)


def _prepare(db: Session, item_id: int) -> SettlementAttempt | None:
    def _work(session: Session):
        item = (
            session.query(AuctionItem)
            .filter(AuctionItem.id == item_id)
            .with_for_update()
            .one_or_none()
        )
        if item is None:
            raise DomainError(404, "拍品不存在")
        now_v = clock_svc.now(session)
        if item.status == "SETTLING":
            return None  # 另一会话已完成 PREPARED，交给 finalize
        if item.status != "OPEN":
            return None
        if now_v < item.deadline:
            return None  # 未到期

        active_bids = (
            session.query(Bid)
            .filter(Bid.item_id == item_id, Bid.status == "ACTIVE")
            .with_for_update()
            .order_by(Bid.id)
            .all()
        )

        if _is_uniform(item):
            attempt = _prepare_uniform(session, item, active_bids, now_v)
        else:
            attempt = _prepare_classic(session, item, active_bids, now_v)

        session.add(attempt)
        session.flush()
        item.status = "SETTLING"
        item.version += 1
        crash_hook(session, "settle_after_prepare")  # 崩溃：本事务回滚，整体可重做
        return attempt

    return run_transaction(db, _work)


def _prepare_classic(session: Session, item: AuctionItem,
                     active_bids: list[Bid], now_v: datetime) -> SettlementAttempt:
    winner_bid_id: int | None = None
    sale_price: int | None = None
    if active_bids:
        ranked = rank_bids(
            [RankedBid(b.id, b.wallet_id, b.max_price, b.accept_seq) for b in active_bids]
        )
        winner_bid = next(b for b in active_bids if b.id == ranked[0].bid_id)
        sale_price = leading_price(
            item.start_price,
            item.increment,
            [RankedBid(b.id, b.wallet_id, b.max_price, b.accept_seq) for b in active_bids],
        )
        winner_bid_id = winner_bid.id

        # 钱包按 id 升序逐个加锁（统一锁序），冻结释放与扣款同事务
        wallet_ids = sorted({b.wallet_id for b in active_bids})
        wallets = {wid: _lock_wallet(session, wid) for wid in wallet_ids}
        for bid in active_bids:
            if bid.id == winner_bid_id:
                bid.status = "FILLED"
                bid.filled_price = sale_price
                bid.filled_quantity = 1
                bid.filled_at = now_v
                winner_wallet = wallets[bid.wallet_id]
                # 只扣成交价；其限价冻结因状态离开 ACTIVE 自动释放未用部分
                winner_wallet.balance -= sale_price
            else:
                bid.status = "LOST"  # 落选即释放冻结
                bid.filled_quantity = 0
            bid.version += 1

    return SettlementAttempt(
        item_id=item.id,
        phase="PREPARED",
        winner_bid_id=winner_bid_id,
        sale_price=sale_price,
        auction_type="CLASSIC",
        note="prepared" if active_bids else "no active bid -> unsold",
    )


def _prepare_uniform(session: Session, item: AuctionItem,
                     active_bids: list[Bid], now_v: datetime) -> SettlementAttempt:
    """统一价专场：按完整冻结快照一次清算，固定配量/统一价/余货并落交付清单。"""
    if not active_bids:
        return SettlementAttempt(
            item_id=item.id,
            phase="PREPARED",
            auction_type="UNIFORM",
            total_demand=0,
            total_allocated=0,
            remaining_quantity=item.quantity,
            clear_price=None,
            total_charged=0,
            note="no active bid -> unsold",
        )

    uniform_bids = [
        UniformBid(
            bid_id=b.id,
            wallet_id=b.wallet_id,
            limit_price=b.max_price,
            quantity=b.quantity,
            accept_seq=b.accept_seq,
        )
        for b in active_bids
    ]
    clearing = clear_uniform(item.quantity, item.start_price, uniform_bids)
    alloc_by_bid = {a.bid_id: a for a in clearing.allocations}

    # 钱包按 id 升序加锁（统一锁序），所有扣款/释放同一事务，绝不跨事务分次扣
    wallet_ids = sorted({b.wallet_id for b in active_bids})
    wallets = {wid: _lock_wallet(session, wid) for wid in wallet_ids}

    total_charged = 0
    for bid in active_bids:
        alloc = alloc_by_bid[bid.id]
        bid.version += 1
        if alloc.allocated > 0:
            charged = clearing.clear_price * alloc.allocated
            total_charged += charged
            bid.status = "FILLED"
            bid.filled_price = clearing.clear_price
            bid.filled_quantity = alloc.allocated
            bid.filled_at = now_v
            wallets[bid.wallet_id].balance -= charged  # 只扣实际获配 × 统一价
        else:
            charged = 0
            bid.status = "LOST"  # 落选/未配到：冻结随状态离开 ACTIVE 全额释放
            bid.filled_quantity = 0
        # 每个参与清算的委托都留痕（含 0 配量），交付清单与扣款同源，可逐条对账
        session.add(
            Allocation(
                item_id=item.id,
                bid_id=bid.id,
                wallet_id=bid.wallet_id,
                accept_seq=bid.accept_seq,
                rank=alloc.rank,
                requested_quantity=alloc.requested,
                allocated_quantity=alloc.allocated,
                limit_price=alloc.limit_price,
                clear_price=alloc.clear_price,
                charged_amount=charged,
            )
        )

    item.remaining_quantity = clearing.remaining_stock
    return SettlementAttempt(
        item_id=item.id,
        phase="PREPARED",
        winner_bid_id=None,  # 统一价多赢家，权威交付以 allocations 为准
        sale_price=clearing.clear_price,
        auction_type="UNIFORM",
        total_demand=clearing.total_demand,
        total_allocated=clearing.total_allocated,
        remaining_quantity=clearing.remaining_stock,
        clear_price=clearing.clear_price,
        total_charged=total_charged,
        note=f"boundary bid={clearing.boundary_bid_id} seq={clearing.boundary_accept_seq}",
    )


def _try_finalize(db: Session, item_id: int) -> dict | None:
    def _work(session: Session):
        item = (
            session.query(AuctionItem)
            .filter(AuctionItem.id == item_id)
            .with_for_update()
            .one_or_none()
        )
        if item is None or item.status != "SETTLING":
            return None
        attempt = (
            session.query(SettlementAttempt)
            .filter(
                SettlementAttempt.item_id == item_id,
                SettlementAttempt.phase == "PREPARED",
            )
            .order_by(SettlementAttempt.id.desc())
            .with_for_update()
            .first()
        )
        if attempt is None:
            return None
        now_v = clock_svc.now(session)
        is_uniform = (attempt.auction_type == "UNIFORM") or _is_uniform(item)
        if is_uniform:
            # 统一价：无单一赢家。无任何获配 -> 流拍；否则 SETTLED，交付以 allocations 为准
            has_allocation = (attempt.total_allocated or 0) > 0
            if not has_allocation:
                item.status = "UNSOLD"
                item.winner_bid_id = None
                item.sale_price = None
            else:
                item.status = "SETTLED"
                item.winner_bid_id = None  # 多赢家，不用单赢家外键
                item.sale_price = attempt.clear_price
                item.remaining_quantity = attempt.remaining_quantity
                # 成交时间戳以阶段一为准，此处补齐缺失
                filled = (
                    session.query(Bid)
                    .filter(Bid.item_id == item_id, Bid.status == "FILLED")
                    .all()
                )
                for b in filled:
                    b.filled_at = b.filled_at or now_v
        else:
            if attempt.winner_bid_id is None:
                item.status = "UNSOLD"
                item.winner_bid_id = None
                item.sale_price = None
            else:
                winner_bid = session.get(Bid, attempt.winner_bid_id)
                item.status = "SETTLED"
                item.winner_bid_id = winner_bid.id
                item.sale_price = attempt.sale_price
                # 成交单时间戳以阶段一为准，此处只补拍品收口
                winner_bid.filled_at = winner_bid.filled_at or now_v
        item.settled_at = now_v
        item.version += 1
        attempt.phase = "COMMITTED"
        attempt.finished_at = now_v
        crash_hook(session, "settle_after_finalize")
        session.flush()
        return _settlement_view(session, item, attempt)

    return run_transaction(db, _work)


def _allocations(session: Session, item_id: int) -> list[Allocation]:
    return (
        session.query(Allocation)
        .filter(Allocation.item_id == item_id)
        .order_by(Allocation.rank, Allocation.id)
        .all()
    )


def _settlement_view(db: Session, item: AuctionItem, attempt: SettlementAttempt) -> dict:
    is_uniform = (attempt.auction_type == "UNIFORM") or _is_uniform(item)
    view = {
        "item_id": item.id,
        "item_title": item.title,
        "auction_type": "UNIFORM" if is_uniform else "CLASSIC",
        "status": item.status,
        "settlement_attempt_id": attempt.id,
        "sale_price": item.sale_price,
        "filled_at": item.settled_at.isoformat() if item.settled_at else None,
    }
    if is_uniform:
        view.update(
            {
                "clear_price": attempt.clear_price,
                "total_demand": attempt.total_demand,
                "total_allocated": attempt.total_allocated,
                "remaining_quantity": attempt.remaining_quantity,
                "total_charged": attempt.total_charged,
                "allocations": _allocation_dicts(db, item.id),
            }
        )
        return view

    # CLASSIC：单赢家口径保持不变
    view.update({"winner_bid_id": item.winner_bid_id, "winner_wallet_id": None,
                 "wallet_name": None})
    if item.winner_bid_id is not None:
        winner = db.get(Bid, item.winner_bid_id)
        wallet = db.get(Wallet, winner.wallet_id)
        view["winner_wallet_id"] = wallet.id
        view["wallet_name"] = wallet.name
    return view


# ---------------------------------------------------------------- 投影
def _bid_dict(bid: Bid) -> dict:
    return {
        "id": bid.id,
        "item_id": bid.item_id,
        "wallet_id": bid.wallet_id,
        "max_price": bid.max_price,
        "quantity": bid.quantity,
        "accept_seq": bid.accept_seq,
        "status": bid.status,
        "frozen_amount": bid.frozen_amount,
        "version": bid.version,
        "filled_price": bid.filled_price,
        "filled_quantity": bid.filled_quantity,
        "filled_at": bid.filled_at.isoformat() if bid.filled_at else None,
    }


def _allocation_dicts(db: Session, item_id: int, viewer_wallet_id: int | None = None,
                      reveal_limits: bool = False) -> list[dict]:
    """交付/试算行。reveal_limits=False（竞拍人视角）时仅本人可见限价。"""
    rows = _allocations(db, item_id)
    out = []
    for a in rows:
        is_mine = viewer_wallet_id is not None and a.wallet_id == viewer_wallet_id
        out.append(
            {
                "allocation_id": a.id,
                "bid_id": a.bid_id,
                "wallet_id": a.wallet_id,
                "wallet_name": db.get(Wallet, a.wallet_id).name,
                "accept_seq": a.accept_seq,
                "rank": a.rank,
                "requested_quantity": a.requested_quantity,
                "allocated_quantity": a.allocated_quantity,
                "clear_price": a.clear_price,
                "charged_amount": a.charged_amount,
                "is_mine": is_mine,
                # 主持人完整快照可看全部限价；竞拍人只能看本人限价
                "limit_price": a.limit_price if (reveal_limits or is_mine) else None,
            }
        )
    return out


def item_dict(db: Session, item: AuctionItem, viewer_wallet_id: int | None) -> dict:
    bids = (
        db.query(Bid)
        .filter(Bid.item_id == item.id)
        .order_by(Bid.accept_seq)
        .all()
    )
    active = [b for b in bids if b.status == "ACTIVE"]
    uniform = _is_uniform(item)

    bid_views = []
    for b in bids:
        is_mine = viewer_wallet_id is not None and b.wallet_id == viewer_wallet_id
        bid_views.append(
            {
                "bid_id": b.id,
                "wallet_id": b.wallet_id,
                "wallet_name": db.get(Wallet, b.wallet_id).name,
                "accept_seq": b.accept_seq,
                "status": b.status,
                "is_mine": is_mine,
                "quantity": b.quantity,
                # 隐藏限价：只有委托人本人能看到自己的限价；主持人也看不到他人限价
                "max_price": b.max_price if is_mine else None,
            }
        )

    base = {
        "id": item.id,
        "title": item.title,
        "description": item.description,
        "auction_type": item.auction_type,
        "start_price": item.start_price,
        "increment": item.increment,
        "quantity": item.quantity,
        "remaining_quantity": item.remaining_quantity,
        "deadline": item.deadline.isoformat() if item.deadline else None,
        "status": item.status,
        "version": item.version,
        "active_bid_count": len(active),
        "winner_wallet_id": None,
        "winner_name": None,
        "sale_price": item.sale_price,
        "settled_at": item.settled_at.isoformat() if item.settled_at else None,
        "bids": bid_views,
    }

    if uniform:
        total_demand = sum(b.quantity for b in active)
        base.update(
            {
                "leading_price": None,
                "leader_wallet_id": None,
                "leader_name": None,
                "reserve_price": item.start_price,
                "total_demand": total_demand,
                # 截止后附上交付清单（竞拍人视角，他人限价隐藏）
                "allocations": (
                    _allocation_dicts(db, item.id, viewer_wallet_id)
                    if item.status in ("SETTLED", "SETTLING") else []
                ),
            }
        )
        return base

    # CLASSIC：保留原领先价/领先人投影
    ranked_input = [RankedBid(b.id, b.wallet_id, b.max_price, b.accept_seq) for b in active]
    lead_price = leading_price(item.start_price, item.increment, ranked_input)
    ordered = rank_bids(ranked_input)
    leader_id = ordered[0].bid_id if ordered else None

    winner_name = None
    winner_wallet_id = None
    if item.winner_bid_id is not None:
        winner = db.get(Bid, item.winner_bid_id)
        winner_wallet_id = winner.wallet_id
        winner_name = db.get(Wallet, winner.wallet_id).name

    base.update(
        {
            "leading_price": lead_price,
            "leader_wallet_id": db.get(Bid, leader_id).wallet_id if leader_id else None,
            "leader_name": (
                db.get(Wallet, db.get(Bid, leader_id).wallet_id).name if leader_id else None
            ),
            "winner_wallet_id": winner_wallet_id,
            "winner_name": winner_name,
            "reserve_price": None,
            "total_demand": None,
            "allocations": [],
        }
    )
    return base


def list_items(db: Session, viewer_wallet_id: int | None) -> list[dict]:
    items = db.query(AuctionItem).order_by(AuctionItem.id).all()
    return [item_dict(db, it, viewer_wallet_id) for it in items]


def wallet_view(db: Session, wallet_id: int) -> dict:
    wallet = db.get(Wallet, wallet_id)
    if wallet is None:
        raise DomainError(404, "钱包不存在")
    frozen = _frozen_total(db, wallet_id)
    return {
        "id": wallet.id,
        "name": wallet.name,
        "balance": wallet.balance,
        "frozen_total": frozen,
        "available": wallet.balance - frozen,
        "is_host": wallet.is_host,
    }


def frozen_rows(db: Session, wallet_id: int) -> list[dict]:
    rows = db.execute(
        text(
            """
            SELECT b.id AS bid_id, b.item_id, i.title AS item_title, i.auction_type,
                   b.max_price AS unit_price, b.quantity,
                   b.frozen_amount, b.accept_seq, b.status
            FROM bids b JOIN auction_items i ON i.id = b.item_id
            WHERE b.wallet_id = :w AND b.status = 'ACTIVE'
            ORDER BY b.accept_seq
            """
        ),
        {"w": wallet_id},
    ).mappings().all()
    return [dict(r) for r in rows]


def delivery_rows(db: Session, wallet_id: int | None = None) -> list[dict]:
    """统一价专场个人/全场交付清单：只列真正获配（allocated>0）的行。

    落选（0 配量）不进待交清单，但保留在 allocations 台账里供解释。
    """
    q = (
        db.query(Allocation, AuctionItem, Wallet)
        .join(AuctionItem, AuctionItem.id == Allocation.item_id)
        .join(Wallet, Wallet.id == Allocation.wallet_id)
        .filter(Allocation.allocated_quantity > 0)
    )
    if wallet_id is not None:
        q = q.filter(Allocation.wallet_id == wallet_id)
    q = q.order_by(Allocation.item_id, Allocation.rank, Allocation.id)
    out = []
    for alloc, item, wallet in q.all():
        out.append(
            {
                "item_id": item.id,
                "item_title": item.title,
                "auction_type": item.auction_type,
                "bid_id": alloc.bid_id,
                "wallet_id": wallet.id,
                "wallet_name": wallet.name,
                "allocated_quantity": alloc.allocated_quantity,
                "clear_price": alloc.clear_price,
                "charged_amount": alloc.charged_amount,
                "accept_seq": alloc.accept_seq,
            }
        )
    return out


def trade_rows(db: Session, wallet_id: int | None = None) -> list[dict]:
    """成交单：CLASSIC 单赢家 + UNIFORM 多赢家（按交付清单），均含数量与单位价。"""
    out: list[dict] = []
    # CLASSIC：拍品单赢家外键
    classic_q = text(
        """
        SELECT i.id AS item_id, i.title AS item_title, i.auction_type, b.id AS bid_id,
               b.wallet_id, w.name AS wallet_name, b.filled_price AS sale_price,
               1 AS allocated_quantity, b.filled_price AS charged_amount,
               b.filled_at, sa.id AS settlement_attempt_id
        FROM auction_items i
        JOIN bids b ON b.id = i.winner_bid_id
        JOIN wallets w ON w.id = b.wallet_id
        JOIN settlement_attempts sa
          ON sa.item_id = i.id AND sa.phase = 'COMMITTED'
        WHERE i.status = 'SETTLED' AND i.auction_type = 'CLASSIC'
        """
        + (" AND b.wallet_id = :w " if wallet_id is not None else "")
    )
    # UNIFORM：交付清单即权威成交，每个获配委托一行
    uniform_q = text(
        """
        SELECT i.id AS item_id, i.title AS item_title, i.auction_type, a.bid_id,
               a.wallet_id, w.name AS wallet_name, a.clear_price AS sale_price,
               a.allocated_quantity, a.charged_amount,
               b.filled_at, sa.id AS settlement_attempt_id
        FROM allocations a
        JOIN auction_items i ON i.id = a.item_id
        JOIN wallets w ON w.id = a.wallet_id
        JOIN bids b ON b.id = a.bid_id
        JOIN settlement_attempts sa
          ON sa.item_id = i.id AND sa.phase = 'COMMITTED'
        WHERE i.status = 'SETTLED' AND a.allocated_quantity > 0
        """
        + (" AND a.wallet_id = :w " if wallet_id is not None else "")
    )
    params = {"w": wallet_id} if wallet_id is not None else {}
    for q in (classic_q, uniform_q):
        for r in db.execute(q, params).mappings().all():
            d = dict(r)
            d["filled_at"] = d["filled_at"].isoformat() if d["filled_at"] else None
            out.append(d)
    out.sort(key=lambda d: (d["item_id"], d["bid_id"]))
    return out


def list_trades_all(db: Session) -> list[dict]:
    return trade_rows(db, None)


# ------------------------------------------------- 统一价试算与结算快照
def preview_uniform(db: Session, item_id: int, viewer_wallet_id: int) -> dict:
    """只读试算：基于当前 ACTIVE 完整冻结快照推演，不落库、不冻结、不改变任何状态。

    改量/撤单后再试算即得到新结果（废旧试算天然失效，因为它从不持久化）。
    """
    item = db.get(AuctionItem, item_id)
    if item is None:
        raise DomainError(404, "拍品不存在")
    if not _is_uniform(item):
        raise DomainError(422, "该拍品不是统一价专场，无多件试算")
    active = (
        db.query(Bid)
        .filter(Bid.item_id == item_id, Bid.status == "ACTIVE")
        .order_by(Bid.accept_seq)
        .all()
    )
    uniform_bids = [
        UniformBid(b.id, b.wallet_id, b.max_price, b.quantity, b.accept_seq) for b in active
    ]
    clearing = clear_uniform(item.quantity, item.start_price, uniform_bids)
    rows = []
    for alloc in clearing.allocations:
        bid = next(b for b in active if b.id == alloc.bid_id)
        is_mine = bid.wallet_id == viewer_wallet_id
        rows.append(
            {
                "bid_id": bid.id,
                "wallet_id": bid.wallet_id,
                "wallet_name": db.get(Wallet, bid.wallet_id).name,
                "accept_seq": alloc.accept_seq,
                "rank": alloc.rank,
                "requested_quantity": alloc.requested,
                "projected_allocated": alloc.allocated,
                "projected_clear_price": alloc.clear_price,
                "is_mine": is_mine,
                # 试算阶段限价仍属隐私：仅本人可见
                "limit_price": alloc.limit_price if is_mine else None,
            }
        )
    my_row = next((r for r in rows if r["is_mine"]), None)
    return {
        "item_id": item.id,
        "status": item.status,
        "quantity": item.quantity,
        "reserve_price": item.start_price,
        "total_demand": clearing.total_demand,
        "demand_covers_stock": clearing.demand_covers_stock,
        "projected_clear_price": clearing.clear_price,
        "projected_remaining_stock": clearing.remaining_stock,
        "boundary_bid_id": clearing.boundary_bid_id,
        "boundary_accept_seq": clearing.boundary_accept_seq,
        "my_projection": my_row,
        "ranked": rows,
    }


def settlement_snapshot(db: Session, item_id: int) -> dict:
    """主持人可查的完整冻结快照：截止后含全部限价、配量、统一价与扣款，可逐行解释。"""
    item = db.get(AuctionItem, item_id)
    if item is None:
        raise DomainError(404, "拍品不存在")
    attempt = (
        db.query(SettlementAttempt)
        .filter(SettlementAttempt.item_id == item_id)
        .order_by(SettlementAttempt.id.desc())
        .first()
    )
    if attempt is None:
        raise DomainError(409, "该拍品尚未产生结算台账")
    return {
        "item_id": item.id,
        "item_title": item.title,
        "auction_type": attempt.auction_type or item.auction_type,
        "status": item.status,
        "settlement_attempt_id": attempt.id,
        "phase": attempt.phase,
        "clear_price": attempt.clear_price,
        "sale_price": attempt.sale_price,
        "total_demand": attempt.total_demand,
        "total_allocated": attempt.total_allocated,
        "remaining_quantity": attempt.remaining_quantity,
        "total_charged": attempt.total_charged,
        "note": attempt.note,
        # 主持人视角：揭示全部限价（截止后这些限价已被使用，不再是未用到的隐私）
        "allocations": _allocation_dicts(db, item_id, viewer_wallet_id=None,
                                         reveal_limits=True),
    }
