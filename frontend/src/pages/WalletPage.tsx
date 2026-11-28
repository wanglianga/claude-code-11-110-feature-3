import { useEffect, useState } from "react";
import { api } from "../api";
import type { BidInfo, DeliveryRow, FrozenRow, WalletInfo } from "../types";

export default function WalletPage() {
  const [wallet, setWallet] = useState<WalletInfo | null>(null);
  const [frozen, setFrozen] = useState<FrozenRow[]>([]);
  const [deliveries, setDeliveries] = useState<DeliveryRow[]>([]);
  const [bids, setBids] = useState<BidInfo[]>([]);

  const load = () => {
    api.wallet().then(setWallet).catch(() => undefined);
    api.frozen().then(setFrozen).catch(() => undefined);
    api.deliveries().then(setDeliveries).catch(() => undefined);
    api.myBids().then(setBids).catch(() => undefined);
  };
  useEffect(() => {
    load();
    const timer = setInterval(load, 3000);
    return () => clearInterval(timer);
  }, []);

  if (!wallet) return <div>加载中…</div>;

  return (
    <div className="detail-layout">
      <section className="card">
        <h2>我的钱包（虚构积分）</h2>
        <div className="wallet-stats">
          <div><span>累计积分</span><strong>{wallet.balance}</strong></div>
          <div><span>冻结总额</span><strong>{wallet.frozen_total}</strong></div>
          <div><span>可用积分</span><strong className="lead-price">{wallet.available}</strong></div>
        </div>
        <p className="hint">可用 = 累计积分 − 全部有效委托冻结；统一价按 数量 × 单位限价 冻结，跨品总冻结不得超过钱包。成交只扣实际获配 × 统一价，未用部分自动退回。</p>

        <h3>当前冻结（个人预留）</h3>
        <table className="table">
          <thead><tr><th>拍品</th><th>委托号</th><th>接受序号</th><th>单位限价</th><th>数量</th><th>冻结积分</th></tr></thead>
          <tbody>
            {frozen.map((r) => (
              <tr key={r.bid_id}>
                <td>{r.item_title}{r.auction_type === "UNIFORM" && "（统一价）"}</td>
                <td>{r.bid_id}</td><td>{r.accept_seq}</td>
                <td>{r.unit_price}</td><td>{r.quantity}</td><td>{r.frozen_amount}</td>
              </tr>
            ))}
            {frozen.length === 0 && <tr><td colSpan={6} className="muted">暂无冻结</td></tr>}
          </tbody>
        </table>
      </section>

      <section className="card">
        <h3>我的交付清单（统一价真正获配；0 配量不列待交）</h3>
        <table className="table">
          <thead><tr><th>拍品</th><th>委托号</th><th>获配数量</th><th>统一价</th><th>扣费积分</th></tr></thead>
          <tbody>
            {deliveries.map((d) => (
              <tr key={d.bid_id}>
                <td>{d.item_title}</td><td>{d.bid_id}</td>
                <td>{d.allocated_quantity}</td><td>{d.clear_price}</td><td>{d.charged_amount}</td>
              </tr>
            ))}
            {deliveries.length === 0 && <tr><td colSpan={5} className="muted">暂无交付</td></tr>}
          </tbody>
        </table>
      </section>

      <section className="card">
        <h3>我的全部委托</h3>
        <table className="table">
          <thead><tr><th>委托号</th><th>拍品</th><th>单位限价</th><th>数量</th><th>接受序号</th><th>状态</th><th>获配/成交价</th></tr></thead>
          <tbody>
            {bids.map((b) => (
              <tr key={b.id}>
                <td>{b.id}</td><td>{b.item_id}</td><td>{b.max_price}</td><td>{b.quantity}</td>
                <td>{b.accept_seq}</td><td>{b.status}</td>
                <td>
                  {b.filled_price != null
                    ? `${b.filled_quantity ?? 1} 件 @ ${b.filled_price}`
                    : "—"}
                </td>
              </tr>
            ))}
            {bids.length === 0 && <tr><td colSpan={7} className="muted">暂无委托</td></tr>}
          </tbody>
        </table>
      </section>
    </div>
  );
}
