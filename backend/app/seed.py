"""虚构种子数据：测试账号与示例拍品（积分仅为模拟数字）。"""
from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from . import clock as clock_svc
from .models import AuctionItem, UserAuth, Wallet
from .security import hash_password
from datetime import timedelta

logger = logging.getLogger("auction")

ACCOUNTS = [
    # username, password, wallet name, balance, is_host
    ("host", "host123", "主持台钱包", 0, True),
    ("alice", "alice123", "甲的钱包", 1000, False),
    ("bob", "bob123", "乙的钱包", 1000, False),
    ("carol", "carol123", "丙的钱包", 1000, False),
    ("dave", "dave123", "丁的钱包", 500, False),
]


def seed_all(db: Session) -> None:
    if db.query(UserAuth).count() > 0:
        return
    now_v = clock_svc.now(db)
    for username, password, wallet_name, balance, is_host in ACCOUNTS:
        wallet = Wallet(name=wallet_name, balance=balance, is_host=is_host)
        db.add(wallet)
        db.flush()
        db.add(
            UserAuth(
                username=username,
                password_hash=hash_password(password),
                wallet_id=wallet.id,
                is_host=is_host,
            )
        )
    db.add(
        AuctionItem(
            title="社团纪念徽章（示例）",
            description="虚构拍品，仅用于模拟竞拍演示",
            start_price=100,
            increment=10,
            deadline=now_v + timedelta(minutes=10),
            status="OPEN",
        )
    )
    db.add(
        AuctionItem(
            title="周年演出前排席位（示例）",
            description="虚构拍品，仅用于模拟竞拍演示",
            start_price=200,
            increment=20,
            deadline=now_v + timedelta(hours=1),
            status="OPEN",
        )
    )
    # 同质多件统一价专场：10 件同款纪念品、单位底价 50
    db.add(
        AuctionItem(
            title="同款纪念徽章十连（统一价示例）",
            description="同质多件统一价专场：整数库存 10，单位底价 50，截止按限价降序、接受序号升序统一清算",
            start_price=50,
            increment=1,  # 统一价不使用固定增幅，占位满足正整数约束
            auction_type="UNIFORM",
            quantity=10,
            remaining_quantity=10,
            deadline=now_v + timedelta(hours=2),
            status="OPEN",
        )
    )
    db.commit()
    logger.info("种子数据已写入：5 个账号、2 个单件拍品、1 个统一价多件拍品")
