import { useCallback, useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import { api, ApiError } from "../api";
import { useAuth } from "../auth";
import type { BidInfo, ItemInfo, SettlementSnapshot, UniformPreview } from "../types";

const BID_STATUS: Record<string, string> = {
  ACTIVE: "有效",
  WITHDRAWN: "已撤回",
  OUTBID: "已被超越",
  FILLED: "成交",
  LOST: "落选",
};

export default function ItemDetailPage() {
  const { id } = useParams<{ id: string }>();
  const itemId = Number(id);
  const { user } = useAuth();
  const [item, setItem] = useState<ItemInfo | null>(null);
  const [myBids, setMyBids] = useState<BidInfo[]>([]);
  const [preview, setPreview] = useState<UniformPreview | null>(null);
  const [snapshot, setSnapshot] = useState<SettlementSnapshot | null>(null);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  // 经典单件表单
  const [price, setPrice] = useState("");
  const [raisePrice, setRaisePrice] = useState("");
  // 统一价表单
  const [qty, setQty] = useState("1");
  const [limitPrice, setLimitPrice] = useState("");
  const [updQty, setUpdQty] = useState("");
  const [updLimit, setUpdLimit] = useState("");

  const load = useCallback(() => {
    api.item(itemId).then(setItem).catch(() => undefined);
    api.myBids().then(setMyBids).catch(() => undefined);
  }, [itemId]);

  useEffect(() => {
    load();
    const timer = setInterval(load, 2500);
    return () => clearInterval(timer);
  }, [load]);

  if (!item) return <div>加载中…</div>;

  const isUniform = item.auction_type === "UNIFORM";
  const myActiveView = item.bids.find((b) => b.is_mine && b.status === "ACTIVE");
  // 乐观锁版本号来自本人委托接口；旧页用过期版本提交会被服务端拒绝
  const myActiveBid = myBids.find((b) => b.id === myActiveView?.bid_id && b.status === "ACTIVE");
  const closed = item.status !== "OPEN";

  const guard = (fn: () => Promise<void>) => async () => {
    setMessage(null);
    try {
      await fn();
      load();
    } catch (err) {
      setMessage({ ok: false, text: err instanceof ApiError ? err.message : "操作失败" });
    }
  };

  // ---------------- 经典单件
  const placeClassic = guard(async () => {
    await api.placeBid(itemId, Number(price), item!.version);
    setPrice("");
    setMessage({ ok: true, text: "委托已受理并冻结全部限价" });
  });

  const raiseClassic = guard(async () => {
    if (!myActiveBid) return;
    await api.raiseBid(myActiveBid.id, Number(raisePrice), myActiveBid.version);
    setRaisePrice("");
    setMessage({ ok: true, text: "提价成功，接受序号保持不变" });
  });

  // ---------------- 统一价多件
  const placeUniform = guard(async () => {
    await api.placeBid(itemId, Number(limitPrice), item!.version, Number(qty));
    setLimitPrice("");
    setMessage({ ok: true, text: `委托已受理，按 ${Number(qty)} × ${Number(limitPrice)} 冻结积分` });
  });

  const updateUniform = guard(async () => {
    if (!myActiveBid) return;
    await api.updateBid(myActiveBid.id, myActiveBid.version, {
      new_quantity: updQty ? Number(updQty) : null,
      new_limit_price: updLimit ? Number(updLimit) : null,
    });
    setUpdQty("");
    setUpdLimit("");
    setPreview(null); // 改量废旧试算
    setMessage({ ok: true, text: "改单成功，接受序号不变，冻结已按新数量/限价重算" });
  });

  const withdraw = guard(async () => {
    if (!myActiveBid) return;
    await api.withdrawBid(myActiveBid.id, myActiveBid.version);
    setPreview(null);
    setMessage({ ok: true, text: "已撤回，冻结积分立即释放" });
  });

  const runPreview = guard(async () => {
    const p = await api.previewUniform(itemId);
    setPreview(p);
  });

  const loadSnapshot = guard(async () => {
    const s = await api.settlement(itemId);
    setSnapshot(s);
  });

  return (
    <div className="detail-layout">
      <section className="card">
        <div className="item-title-row">
          <h2>{item.title}</h2>
          <span className={`badge badge-${item.status.toLowerCase()}`}>
            {item.status === "OPEN" ? "竞拍中" : item.status === "SETTLED" ? "已成交" : item.status === "UNSOLD" ? "流拍" : "结算中"}
          </span>
          {isUniform && <span className="badge badge-open">统一价专场 · 同质多件</span>}
        </div>
        <p className="muted">{item.description}</p>

        {isUniform ? (
          <dl className="kv">
            <div><dt>整数库存 / 剩余</dt><dd>{item.quantity} / {item.remaining_quantity ?? item.quantity}</dd></div>
            <div><dt>单位底价</dt><dd>{item.reserve_price}</dd></div>
            <div><dt>截止（虚拟时间）</dt><dd>{new Date(item.deadline).toLocaleString("zh-CN", { hour12: false })}</dd></div>
            <div><dt>当前总需求 / 有效委托</dt><dd>{item.total_demand} 件 / {item.active_bid_count} 份</dd></div>
            {item.sale_price != null && <div><dt>统一成交价（每件）</dt><dd><strong className="lead-price">{item.sale_price}</strong></dd></div>}
          </dl>
        ) : (
          <dl className="kv">
            <div><dt>起价 / 固定增幅</dt><dd>{item.start_price} / {item.increment}</dd></div>
            <div><dt>截止（虚拟时间）</dt><dd>{new Date(item.deadline).toLocaleString("zh-CN", { hour12: false })}</dd></div>
            <div><dt>领先价（一人为起价；多人为 min(最高限价, 次高限价+增幅)）</dt><dd><strong className="lead-price">{item.leading_price ?? "—"}</strong></dd></div>
            <div><dt>领先人</dt><dd>{item.leader_name ?? "—"}</dd></div>
            {item.sale_price != null && <div><dt>成交价 / 得主</dt><dd>{item.sale_price} · {item.winner_name}</dd></div>}
          </dl>
        )}

        {message && <div className={message.ok ? "notice" : "error"}>{message.text}</div>}

        {/* ---------------- 统一价交互 ---------------- */}
        {isUniform && !closed && !myActiveBid && (
          <form className="action-row" onSubmit={(e) => { e.preventDefault(); void placeUniform(); }}>
            <label>需求数量（正整数，一人一份）
              <input type="number" min={1} max={item.quantity ?? 1} value={qty}
                     onChange={(e) => setQty(e.target.value)} required />
            </label>
            <label>单位限价（≥ 底价 {item.reserve_price}）
              <input type="number" min={item.reserve_price ?? 1} value={limitPrice}
                     onChange={(e) => setLimitPrice(e.target.value)} required />
            </label>
            <button className="btn btn-primary" disabled={!limitPrice}>提交委托</button>
            <span className="hint">受理即按 数量 × 限价 冻结积分；低于底价或超库存将被拒绝</span>
          </form>
        )}

        {isUniform && !closed && myActiveBid && (
          <div className="action-row">
            <form className="inline-form" onSubmit={(e) => { e.preventDefault(); void updateUniform(); }}>
              <label>改数量（当前 {myActiveBid.quantity}）
                <input type="number" min={1} max={item.quantity ?? 1} value={updQty}
                       onChange={(e) => setUpdQty(e.target.value)} placeholder="留空不改" />
              </label>
              <label>改单位限价（当前 {myActiveBid.max_price}）
                <input type="number" min={item.reserve_price ?? 1} value={updLimit}
                       onChange={(e) => setUpdLimit(e.target.value)} placeholder="留空不改" />
              </label>
              <button className="btn btn-primary" disabled={!updQty && !updLimit}>改单（保留序号）</button>
            </form>
            <button className="btn btn-danger" onClick={() => void withdraw()}>撤回委托（释放冻结）</button>
          </div>
        )}

        {isUniform && !closed && (
          <div className="action-row">
            <button className="btn" onClick={() => void runPreview()}>试算我的获配（只读，不落库）</button>
            {preview && (
              <span className="hint">
                预估统一价 <strong>{preview.projected_clear_price ?? "—"}</strong> ·
                余货 {preview.projected_remaining_stock} ·
                需求{preview.demand_covers_stock ? "覆盖" : "不足"}库存
                {preview.my_projection ? `；我预配 ${preview.my_projection.projected_allocated} 件` : "；我暂无有效委托"}
              </span>
            )}
          </div>
        )}

        {/* ---------------- 经典单件交互 ---------------- */}
        {!isUniform && !closed && !myActiveBid && (
          <form className="action-row" onSubmit={(e) => { e.preventDefault(); void placeClassic(); }}>
            <label>提交最高委托（限价）
              <input type="number" min={item.start_price} value={price}
                     onChange={(e) => setPrice(e.target.value)} required />
            </label>
            <button className="btn btn-primary" disabled={!price}>提交委托</button>
            <span className="hint">低于起价 {item.start_price} 将被拒绝；受理即冻结全部限价</span>
          </form>
        )}

        {!isUniform && !closed && myActiveBid && (
          <div className="action-row">
            <form className="inline-form" onSubmit={(e) => { e.preventDefault(); void raiseClassic(); }}>
              <label>提价（保留原接受序号，当前限价 {myActiveBid.max_price}）
                <input type="number" value={raisePrice} onChange={(e) => setRaisePrice(e.target.value)}
                       min={myActiveBid.max_price + 1} required />
              </label>
              <button className="btn btn-primary" disabled={!raisePrice}>提价</button>
            </form>
            <button className="btn btn-danger" onClick={() => void withdraw()}>撤回委托（释放冻结）</button>
          </div>
        )}

        {closed && <div className="notice">拍品已结束，不再接受委托、改单或撤回。</div>}
        {isUniform && closed && user?.is_host && (
          <div className="action-row">
            <button className="btn" onClick={() => void loadSnapshot()}>查看完整清算快照（主持人）</button>
          </div>
        )}
      </section>

      {/* 统一价试算明细 */}
      {isUniform && preview && !closed && (
        <section className="card">
          <h3>试算排序（限价降序、接受序号升序；他人限价 🔒）</h3>
          <table className="table">
            <thead>
              <tr><th>名次</th><th>委托人</th><th>需求</th><th>预估获配</th><th>单位限价</th><th>预估统一价</th></tr>
            </thead>
            <tbody>
              {preview.ranked.map((r) => (
                <tr key={r.bid_id} className={r.is_mine ? "row-mine" : ""}>
                  <td>{r.rank + 1}</td>
                  <td>{r.wallet_name}{r.is_mine && "（我）"}</td>
                  <td>{r.requested_quantity}</td>
                  <td>{r.projected_allocated}</td>
                  <td>{r.is_mine ? r.limit_price : "🔒 隐藏"}</td>
                  <td>{r.projected_clear_price ?? "—"}</td>
                </tr>
              ))}
              {preview.ranked.length === 0 && <tr><td colSpan={6} className="muted">暂无有效委托</td></tr>}
            </tbody>
          </table>
          <p className="hint">试算基于当前完整冻结快照即时推演，不落库；任何改量/撤回后请重新试算，旧结果自动作废。</p>
        </section>
      )}

      {/* 委托簿 */}
      <section className="card">
        <h3>委托簿（他人限价显示为 🔒 隐藏）</h3>
        <table className="table">
          <thead>
            <tr>
              <th>接受序号</th><th>委托人</th>
              {isUniform && <th>数量</th>}
              <th>{isUniform ? "单位限价" : "限价"}</th><th>状态</th>
              {isUniform && <th>获配/成交价</th>}
            </tr>
          </thead>
          <tbody>
            {item.bids.map((b) => (
              <tr key={b.bid_id} className={b.is_mine ? "row-mine" : ""}>
                <td>{b.accept_seq}</td>
                <td>{b.wallet_name}{b.is_mine && "（我）"}</td>
                {isUniform && <td>{b.quantity}</td>}
                <td>{b.is_mine ? b.max_price : "🔒 隐藏"}</td>
                <td>{BID_STATUS[b.status] ?? b.status}</td>
                {isUniform && (
                  <td>
                    {b.status === "FILLED"
                      ? `已成交 ${myBids.find((x) => x.id === b.bid_id)?.filled_quantity ?? ""} 件（见交付清单）`
                      : b.status === "LOST" ? "未获配" : "—"}
                  </td>
                )}
              </tr>
            ))}
            {item.bids.length === 0 && <tr><td colSpan={isUniform ? 6 : 4} className="muted">暂无委托</td></tr>}
          </tbody>
        </table>
        <p className="hint">主持人与其他竞拍人都无法看到尚未用到的限价；只有本人能看到自己的限价。</p>
        {user?.is_host && <p className="hint">主持台账号同样看不到他人限价（服务端投影层强制）；截止后可在主持台查看完整清算快照。</p>}
      </section>

      {/* 统一价截止后交付清单 */}
      {isUniform && closed && item.allocations.length > 0 && (
        <section className="card">
          <h3>交付清单（剩余库存 {item.remaining_quantity} 件；0 配量不进待交）</h3>
          <table className="table">
            <thead>
              <tr><th>名次</th><th>委托人</th><th>需求</th><th>获配</th><th>统一价</th><th>扣费</th></tr>
            </thead>
            <tbody>
              {item.allocations.map((a) => (
                <tr key={a.bid_id} className={a.is_mine ? "row-mine" : ""}>
                  <td>{a.rank + 1}</td>
                  <td>{a.wallet_name}{a.is_mine && "（我）"}</td>
                  <td>{a.requested_quantity}</td>
                  <td>{a.allocated_quantity}</td>
                  <td>{a.clear_price ?? "—"}</td>
                  <td>{a.charged_amount}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}

      {/* 主持人完整清算快照：揭示全部限价与配量/定价依据 */}
      {isUniform && closed && user?.is_host && snapshot && (
        <section className="card">
          <h3>主持人完整清算快照（台账 #{snapshot.settlement_attempt_id} · {snapshot.phase}）</h3>
          <p className="hint">
            总需求 {snapshot.total_demand} · 总获配 {snapshot.total_allocated} · 余货 {snapshot.remaining_quantity} ·
            统一价 {snapshot.clear_price ?? "—"} · 共扣 {snapshot.total_charged} · 依据：{snapshot.note}
          </p>
          <table className="table">
            <thead>
              <tr><th>名次</th><th>委托人</th><th>单位限价</th><th>需求</th><th>获配</th><th>统一价</th><th>扣费</th></tr>
            </thead>
            <tbody>
              {snapshot.allocations.map((a) => (
                <tr key={a.bid_id}>
                  <td>{a.rank + 1}</td>
                  <td>{a.wallet_name}</td>
                  <td>{a.limit_price}</td>
                  <td>{a.requested_quantity}</td>
                  <td>{a.allocated_quantity}</td>
                  <td>{a.clear_price ?? "—"}</td>
                  <td>{a.charged_amount}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </div>
  );
}
