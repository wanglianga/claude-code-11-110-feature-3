from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from .. import services
from ..db import get_db
from ..schemas import ItemCreateIn, ItemOut, ItemUpdateIn, SettlementSnapshotOut
from ..security import CurrentUser, get_current_user, require_host

router = APIRouter(prefix="/api/items", tags=["items"])


@router.get("", response_model=list[ItemOut])
def list_items(db: Session = Depends(get_db),
               user: CurrentUser = Depends(get_current_user)) -> list[dict]:
    return services.list_items(db, user.wallet_id)


@router.get("/{item_id}", response_model=ItemOut)
def get_item(item_id: int, db: Session = Depends(get_db),
             user: CurrentUser = Depends(get_current_user)) -> dict:
    from ..errors import DomainError
    from ..models import AuctionItem

    row = db.get(AuctionItem, item_id)
    if row is None:
        raise DomainError(404, "拍品不存在")
    return services.item_dict(db, row, user.wallet_id)


@router.get("/{item_id}/settlement", response_model=SettlementSnapshotOut)
def settlement_snapshot(item_id: int, db: Session = Depends(get_db),
                        _: CurrentUser = Depends(require_host)) -> dict:
    """主持人可查的完整冻结/清算快照（含全部限价、配量、统一价与扣款依据）。"""
    return services.settlement_snapshot(db, item_id)


@router.post("", response_model=ItemOut, status_code=201)
def create_item(payload: ItemCreateIn, _: CurrentUser = Depends(require_host),
                db: Session = Depends(get_db)) -> dict:
    data = payload.model_dump(exclude_none=True)

    def _work(session: Session):
        return 201, services.create_item(session, data)

    status_code, body, _replayed = services.run_idempotent(
        db, "ITEM", payload.idem_key, data, _work
    )
    return body


@router.patch("/{item_id}", response_model=ItemOut)
def update_item(item_id: int, payload: ItemUpdateIn,
                _: CurrentUser = Depends(require_host), db: Session = Depends(get_db)) -> dict:
    data = payload.model_dump(exclude_none=True)

    def _work(session: Session):
        return services.update_item(session, item_id, data)

    return services.run_transaction(db, _work)
