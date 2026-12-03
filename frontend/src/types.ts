export interface CatalogItem {
  sku_id: string;
  batch_id: string;
  name: string;
  category: string;
  mrp: number;
  available_stock: number;
  expiry_date: string;
  image_url?: string;
  description?: string;
}

export interface CartItem {
  sku_id: string;
  name: string;
  category?: string;
  qty: number;
  agreed_price: number;
  mrp?: number | null;
  available_stock?: number;
  image_url?: string;
  matched_from_catalog?: boolean;
}

export interface CartState {
  session_id: string;
  items: CartItem[];
  mrp_subtotal?: number;
  items_subtotal?: number;
  negotiated_discount_amount?: number;
  discount_amount?: number;
  total_amount: number;
  max_discount_pct?: number;
  max_discount_amount?: number;
  remaining_discount_headroom?: number;
  min_allowed_total?: number;
  verified?: boolean;
}

export interface StockAlert {
  severity: "out_of_stock" | "low_stock";
  sku_id: string;
  name: string;
  requested_qty: number;
  available_stock: number;
  message: string;
  timestamp: string;
}

export interface CopilotMessage {
  id: string;
  kind: "bill" | "discount" | "stock" | "catalog";
  text: string;
  timestamp: string;
}

export interface PriceLookupItem {
  sku_id: string;
  name: string;
  mrp: number;
  min_price: number;
  available_stock: number;
  expiry_date?: string;
}

export interface PriceLookupState {
  query: string;
  items: PriceLookupItem[];
  timestamp: string;
}

export interface GeneratedBill {
  order_id: string;
  bill_code: string;
  customer_name: string;
  customer_phone: string;
  total_amount: number;
  receipt_text: string;
  whatsapp_share_url: string;
}

export interface ExpiryAlert {
  batch_id: string;
  sku_id: string;
  name: string;
  category: string;
  mrp: number;
  quantity: number;
  expiry_date: string;
  days_remaining: number;
  remaining_shelf_life_pct: number | null;
  trigger_reason: string;
  urgency: "critical" | "high" | "medium";
  suggested_discount_pct: number;
}

export interface StockRecommendation {
  batch_id: string;
  sku_id: string;
  name: string;
  category: string;
  mrp: number;
  quantity: number;
  expiry_date: string;
  alert_type: "expiring" | "old_stock";
  days_remaining: number | null;
  days_in_stock: number | null;
  remaining_shelf_life_pct: number | null;
  recent_sold_qty: number;
  trigger_reason: string;
  urgency: "critical" | "high" | "medium";
  suggested_discount_pct: number;
  recommended_price: number;
  savings_amount: number;
  customer_match: boolean;
  past_buyer_count: number;
  priority_score: number;
  pitch_hint: string;
}

export interface WhatsAppMessage {
  message_id: string;
  direction: "outbound" | "inbound";
  msg_type: string;
  phone: string;
  customer_name: string;
  text: string;
  mode: string;
  status: string;
  metadata?: {
    order_id?: string;
    bill_code?: string;
    total_amount?: number;
    whatsapp_share_url?: string;
  };
  timestamp: string;
}

export interface AuditLogEntry {
  log_id: string;
  agent_name: string;
  action: string;
  payload: Record<string, unknown>;
  policy_status: "ALLOWED" | "BLOCKED";
  reason?: string;
  timestamp: string;
}

export interface TranscriptLine {
  id: string;
  speaker: "counter" | "assistant" | "system";
  text: string;
  timestamp: string;
}
