from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from .. import services
from ..db import get_db
from ..schemas import (
    BidOut,
    BidPlaceIn,
    BidRaiseIn,
    BidUpdateIn,
    BidWithdrawIn,
    UniformPreviewOut,
)
from ..security import CurrentUser, get_current_user

router = APIRouter(prefix="/api/bids", tags=["bids"])


@router.post("", response_model=BidOut, status_code=201)
def place_bid(payload: BidPlaceIn, user: CurrentUser = Depends(get_current_user),
              db: Session = Depends(get_db)) -> dict:
    data = payload.model_dump()

    def _work(session: Session):
        body = services.place_bid(
            session,
            wallet_id=user.wallet_id,
            item_id=payload.item_id,
            max_price=payload.max_price,
            expected_item_version=payload.expected_item_version,
            idem_key=payload.idem_key,
            quantity=payload.quantity,
        )
        return 201, body

    status_code, body, _replayed = services.run_idempotent(
        db, "BID", payload.idem_key, data, _work
    )
    return body


@router.post("/raise", response_model=BidOut)
def raise_bid(payload: BidRaiseIn, user: CurrentUser = Depends(get_current_user),
              db: Session = Depends(get_db)) -> dict:
    data = payload.model_dump()

    def _work(session: Session):
        body = services.raise_bid(
            session,
            wallet_id=user.wallet_id,
            bid_id=payload.bid_id,
            new_max_price=payload.new_max_price,
            expected_bid_version=payload.expected_bid_version,
        )
        return 200, body

    _status, body, _replayed = services.run_idempotent(
        db, "BID_RAISE", payload.idem_key, data, _work
    )
    return body


@router.post("/update", response_model=BidOut)
def update_bid(payload: BidUpdateIn, user: CurrentUser = Depends(get_current_user),
               db: Session = Depends(get_db)) -> dict:
    """统一价专场改单：调整数量/单位限价，保留接受序号并重算冻结。"""
    data = payload.model_dump()

    def _work(session: Session):
        body = services.update_bid(
            session,
            wallet_id=user.wallet_id,
            bid_id=payload.bid_id,
            new_quantity=payload.new_quantity,
            new_limit_price=payload.new_limit_price,
            expected_bid_version=payload.expected_bid_version,
        )
        return 200, body

    _status, body, _replayed = services.run_idempotent(
        db, "BID_UPDATE", payload.idem_key, data, _work
    )
    return body


@router.post("/withdraw", response_model=BidOut)
def withdraw_bid(payload: BidWithdrawIn, user: CurrentUser = Depends(get_current_user),
                 db: Session = Depends(get_db)) -> dict:
    data = payload.model_dump()

    def _work(session: Session):
        body = services.withdraw_bid(
            session,
            wallet_id=user.wallet_id,
            bid_id=payload.bid_id,
            expected_bid_version=payload.expected_bid_version,
        )
        return 200, body

    _status, body, _replayed = services.run_idempotent(
        db, "BID_WITHDRAW", payload.idem_key, data, _work
    )
    return body


@router.get("/preview/{item_id}", response_model=UniformPreviewOut)
def preview_uniform(item_id: int, user: CurrentUser = Depends(get_current_user),
                    db: Session = Depends(get_db)) -> dict:
    """统一价试算（只读）：基于当前完整冻结快照推演，改量/撤单后重算即废旧。"""
    return services.preview_uniform(db, item_id, user.wallet_id)


@router.get("/mine", response_model=list[BidOut])
def my_bids(user: CurrentUser = Depends(get_current_user),
            db: Session = Depends(get_db)) -> list[dict]:
    from ..models import Bid

    rows = db.query(Bid).filter(Bid.wallet_id == user.wallet_id).order_by(Bid.id).all()
    return [services._bid_dict(b) for b in rows]
