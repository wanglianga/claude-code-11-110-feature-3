import { useEffect, useState } from "react";
import { api } from "../api";
import { useAuth } from "../auth";
import type { TradeInfo } from "../types";

export default function TradesPage() {
  const { user } = useAuth();
  const [mine, setMine] = useState<TradeInfo[]>([]);
  const [all, setAll] = useState<TradeInfo[]>([]);

  useEffect(() => {
    api.myTrades().then(setMine).catch(() => undefined);
    if (user?.is_host) api.allTrades().then(setAll).catch(() => undefined);
  }, [user]);

  const Table = ({ rows, title }: { rows: TradeInfo[]; title: string }) => (
    <section className="card">
      <h3>{title}</h3>
      <table className="table">
        <thead>
          <tr><th>成交号(台账)</th><th>拍品</th><th>类型</th><th>委托号</th><th>得主</th><th>成交单位价</th><th>数量</th><th>扣费</th><th>成交时间(虚拟)</th></tr>
        </thead>
        <tbody>
          {rows.map((t) => (
            <tr key={`${t.item_id}-${t.bid_id}`}>
              <td>{t.settlement_attempt_id}</td>
              <td>{t.item_title}</td>
              <td>{t.auction_type === "UNIFORM" ? "统一价多件" : "单件增价"}</td>
              <td>{t.bid_id}</td>
              <td>{t.wallet_name}</td>
              <td><strong>{t.sale_price}</strong></td>
              <td>{t.allocated_quantity}</td>
              <td>{t.charged_amount}</td>
              <td>{new Date(t.filled_at).toLocaleString("zh-CN", { hour12: false })}</td>
            </tr>
          ))}
          {rows.length === 0 && <tr><td colSpan={9} className="muted">暂无成交</td></tr>}
        </tbody>
      </table>
      <p className="hint">单件竞拍同品至多一条成交；统一价专场每个真正获配的委托一条（多赢家），扣费 = 统一价 × 获配数量；流拍不产生成交号。</p>
    </section>
  );

  return (
    <div className="detail-layout">
      <Table rows={mine} title="我的成交单" />
      {user?.is_host && <Table rows={all} title="主持台全场成交单" />}
    </div>
  );
}
