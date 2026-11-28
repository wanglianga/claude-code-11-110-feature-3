// 与后端 schemas 对齐的前端类型；行情视图不含他人限价
export interface TokenInfo {
  access_token: string;
  token_type: string;
  wallet_id: number;
  name: string;
  is_host: boolean;
}

export interface ClockInfo {
  now_virtual: string;
  paused: boolean;
  rate: number;
}

export interface BidView {
  bid_id: number;
  wallet_id: number;
  wallet_name: string;
  accept_seq: number;
  status: string;
  is_mine: boolean;
  quantity: number;
  max_price: number | null; // 仅本人可见
}

export interface AllocationView {
  allocation_id?: number | null;
  bid_id: number;
  wallet_id: number;
  wallet_name: string;
  accept_seq: number;
  rank: number;
  requested_quantity: number;
  allocated_quantity: number;
  clear_price: number | null;
  charged_amount: number;
  is_mine: boolean;
  limit_price: number | null;
}

export interface ItemInfo {
  id: number;
  title: string;
  description: string;
  auction_type: "CLASSIC" | "UNIFORM";
  start_price: number;
  increment: number;
  quantity: number | null;
  remaining_quantity: number | null;
  reserve_price: number | null;
  total_demand: number | null;
  deadline: string;
  status: string;
  version: number;
  leading_price: number | null;
  leader_wallet_id: number | null;
  leader_name: string | null;
  active_bid_count: number;
  winner_wallet_id: number | null;
  winner_name: string | null;
  sale_price: number | null;
  settled_at: string | null;
  bids: BidView[];
  allocations: AllocationView[];
}

export interface BidInfo {
  id: number;
  item_id: number;
  wallet_id: number;
  max_price: number;
  quantity: number;
  accept_seq: number;
  status: string;
  frozen_amount: number;
  version: number;
  filled_price: number | null;
  filled_quantity: number | null;
  filled_at: string | null;
}

export interface PreviewRow {
  bid_id: number;
  wallet_id: number;
  wallet_name: string;
  accept_seq: number;
  rank: number;
  requested_quantity: number;
  projected_allocated: number;
  projected_clear_price: number | null;
  is_mine: boolean;
  limit_price: number | null;
}

export interface UniformPreview {
  item_id: number;
  status: string;
  quantity: number;
  reserve_price: number;
  total_demand: number;
  demand_covers_stock: boolean;
  projected_clear_price: number | null;
  projected_remaining_stock: number;
  boundary_bid_id: number | null;
  boundary_accept_seq: number | null;
  my_projection: {
    bid_id: number;
    requested_quantity: number;
    projected_allocated: number;
    projected_clear_price: number | null;
    limit_price: number | null;
  } | null;
  ranked: PreviewRow[];
}

export interface SettlementSnapshot {
  item_id: number;
  item_title: string;
  auction_type: string;
  status: string;
  settlement_attempt_id: number;
  phase: string;
  clear_price: number | null;
  sale_price: number | null;
  total_demand: number | null;
  total_allocated: number | null;
  remaining_quantity: number | null;
  total_charged: number | null;
  note: string;
  allocations: AllocationView[];
}

export interface WalletInfo {
  id: number;
  name: string;
  balance: number;
  frozen_total: number;
  available: number;
  is_host: boolean;
}

export interface FrozenRow {
  item_id: number;
  item_title: string;
  auction_type: string;
  bid_id: number;
  unit_price: number;
  quantity: number;
  frozen_amount: number;
  accept_seq: number;
  status: string;
}

export interface DeliveryRow {
  item_id: number;
  item_title: string;
  auction_type: string;
  bid_id: number;
  wallet_id: number;
  wallet_name: string;
  allocated_quantity: number;
  clear_price: number;
  charged_amount: number;
  accept_seq: number;
}

export interface TradeInfo {
  item_id: number;
  item_title: string;
  auction_type: string;
  bid_id: number;
  wallet_id: number;
  wallet_name: string;
  sale_price: number;
  allocated_quantity: number;
  charged_amount: number;
  filled_at: string;
  settlement_attempt_id: number;
}
